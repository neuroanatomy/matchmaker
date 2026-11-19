"""The two meshgeometry operations Match Maker uses (replaces the ``meshgeometry`` binary).

    smooth_sphere(V, F)     -normalise -scale 0.01 -sphereLaplaceSmooth 1 5000
    curvature_maps(V, F)    -centre -laplaceSmooth 0.5 5 -curv -icurv 20  ->  (curv, sulc)

Everything is uniform-weight neighbour averaging (every triangle contributes the two other
corners to each vertex), so each operation is a sparse matrix product. The results agree with the
old float32 binary to ~1e-5 (curvature, normalised to +-1) and, for the 5000-step sphere
smoothing, to ~2e-4 on the unit sphere: float32 rounding builds up in that slowly-decaying
iteration, so the float64 version here is the more accurate of the two.
"""
import numpy as np
import scipy.sparse as sps


def _neighbour_average(F, n):
    """Sparse matrix A with (A @ P)[i] = mean of the neighbour positions of vertex i, each
    neighbour counted once per triangle it shares with i (as in meshgeometry)."""
    rows = np.concatenate([F[:, 0], F[:, 0], F[:, 1], F[:, 1], F[:, 2], F[:, 2]])
    cols = np.concatenate([F[:, 1], F[:, 2], F[:, 2], F[:, 0], F[:, 0], F[:, 1]])
    M = sps.csr_matrix((np.ones(len(rows)), (rows, cols)), shape=(n, n))
    return sps.diags(1.0 / np.asarray(M.sum(1)).ravel()) @ M


def _vertex_triangle(F, n):
    """Sparse n x nt incidence matrix (vertex <-> its triangles)."""
    nt = len(F)
    return sps.csr_matrix((np.ones(3 * nt), (F.ravel(), np.repeat(np.arange(nt), 3))), shape=(n, nt))


def _centre(P):
    return P - (P.min(0) + P.max(0)) / 2


def _normalise(P):
    X = P - P.mean(0)
    return X * (100.0 / np.linalg.norm(X, axis=1))[:, None]


def _mean_curvature(P, F, A, T, count):
    d = A @ P - P                                   # towards the mean of the neighbours
    nn = np.cross(P[F[:, 1]] - P[F[:, 0]], P[F[:, 2]] - P[F[:, 0]])
    nn /= np.linalg.norm(nn, axis=1)[:, None]
    nv = (T @ nn) / count[:, None]                  # average of the neighbouring triangle normals
    C = -(nv * d).sum(1)
    C = C / (0.95 * np.abs(C).max())
    return np.clip(C, -1.0, 1.0)


def smooth_sphere(V, F, n_iter=5000, lam=1.0):
    """Unit-radius sphere from a parametrisation: normalise, then Laplace smoothing that
    preserves every vertex's distance to the origin (spheres stay spheres)."""
    F = np.asarray(F, dtype=np.int64)
    P = _normalise(np.asarray(V, dtype=np.float64)) * 0.01
    A = _neighbour_average(F, len(P))
    r = np.linalg.norm(P, axis=1)
    for _ in range(n_iter):
        Q = P + lam * (A @ P - P)
        P = Q * (r / np.linalg.norm(Q, axis=1))[:, None]
    return P


def curvature_maps(V, F, icurv_iter=20):
    """(curv, sulc): mean curvature and integrated curvature ("sulcal depth"), both in [-1, 1]."""
    F = np.asarray(F, dtype=np.int64)
    P = _centre(np.asarray(V, dtype=np.float64))
    n = len(P)
    A = _neighbour_average(F, n)
    T = _vertex_triangle(F, n)
    count = 2.0 * np.bincount(F.ravel(), minlength=n)
    for _ in range(5):                               # -laplaceSmooth 0.5 5
        P = P + 0.5 * (A @ P - P)
    curv = _mean_curvature(P, F, A, T, count)
    sulc = curv.copy()
    for k in range(icurv_iter):                      # -icurv: curvature of a progressively smoothed mesh
        sulc += _mean_curvature(P, F, A, T, count) * (1 + k / icurv_iter)
        P = A @ (A @ P)
    return curv, sulc / np.abs(sulc).max()
