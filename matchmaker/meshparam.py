"""Spherical parametrisation of a genus-0 triangle mesh (replaces the ``meshparam`` binary).

Toro & Burnod (2003) NeuroImage: the three Cartesian coordinates of the sphere are three harmonic
functions on the mesh, each with +1/-1 at an antipodal pair of poles and zero along a "great circle"
(the level set found from a preliminary solution that splits the surface area in two halves).
The harmonic values are then converted into angles and the sphere point is cos(angle) per axis.

This is a port of ``meshparam`` (main.c, 2009), keeping its choices (cotangent weights, pole
selection, great-circle constraints eliminated as master/slave pairs, the harmonic -> angle map),
so that it reproduces the binary to numerical precision.

    spherical_parametrisation(V, F) -> sphere vertices (same radius convention as the binary:
                                       R = sqrt(total_area / (3 pi)), centred on the bbox centre of V)
"""
import numpy as np
import scipy.sparse as sps
from scipy.sparse.linalg import splu

_EXPONENT = 0.39   # em_angleFromLaplace(): shape of the harmonic -> angle map


def _edges(F):
    """Unique undirected edges (a < b), sorted lexicographically like msh_setEdges()."""
    e = np.concatenate([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    e = np.sort(e, axis=1)
    e = np.unique(e, axis=0)          # np.unique sorts rows lexicographically
    return e[:, 0].copy(), e[:, 1].copy()


def _tri_areas(V, F):
    return 0.5 * np.linalg.norm(np.cross(V[F[:, 1]] - V[F[:, 0]], V[F[:, 2]] - V[F[:, 0]]), axis=1)


def _cot_weights(V, F, Ea, Eb):
    """coef_e = 0.5 (cot alpha + cot beta) for every edge, in the order of (Ea, Eb)."""
    n = len(V)
    key = Ea.astype(np.int64) * n + Eb
    order = np.argsort(key)
    skey = key[order]
    w = np.zeros(len(Ea))
    for (i, j, k) in ((0, 1, 2), (1, 2, 0), (2, 0, 1)):
        a, b, c = F[:, i], F[:, j], F[:, k]       # angle at a, opposite edge (b, c)
        u, v = V[b] - V[a], V[c] - V[a]
        cot = (u * v).sum(1) / np.linalg.norm(np.cross(u, v), axis=1)
        lo, hi = np.minimum(b, c), np.maximum(b, c)
        idx = order[np.searchsorted(skey, lo.astype(np.int64) * n + hi)]
        np.add.at(w, idx, 0.5 * cot)
    return w


class _Solver:
    """msh_laplace_fe(): Laplace equation with Dirichlet and multifreedom constraints."""

    def __init__(self, V, F):
        self.n = len(V)
        self.Ea, self.Eb = _edges(F)
        self.coef = _cot_weights(V, F, self.Ea, self.Eb)
        # incident edge indices per vertex (static, like NE[])
        e_idx = np.arange(len(self.Ea))
        v = np.concatenate([self.Ea, self.Eb]); e = np.concatenate([e_idx, e_idx])
        o = np.argsort(v, kind="stable")
        self._inc_e = e[o]
        self._inc_ptr = np.searchsorted(v[o], np.arange(self.n + 1))

    def solve(self, dir_idx, dir_val, mfc=None):
        """mfc: list of (slave, master, g) with u_slave = g * u_master (h = 0), in processing order."""
        n, Ea, Eb, coef = self.n, self.Ea.copy(), self.Eb.copy(), self.coef
        isD = np.zeros(n, bool); isD[dir_idx] = True
        B = np.zeros(n); B[dir_idx] = dir_val
        mark = isD.copy()
        # diagonal and off-diagonal entries (Dirichlet rows are identity rows)
        D = np.zeros(n)
        np.add.at(D, self.Ea, coef); np.add.at(D, self.Eb, coef)
        D[isD] = 1.0
        free = ~isD[self.Ea] & ~isD[self.Eb]
        N = np.where(free, -coef, 0.0)
        # Dirichlet neighbours move to the right-hand side
        ma = ~isD[self.Ea] & isD[self.Eb]
        mb = isD[self.Ea] & ~isD[self.Eb]
        np.add.at(B, self.Ea[ma], B[self.Eb[ma]] * coef[ma])
        np.add.at(B, self.Eb[mb], B[self.Ea[mb]] * coef[mb])

        if mfc:
            for sl, ms, g in mfc:
                if mark[sl] or mark[ms]:
                    continue                       # (avoid modifying twice)
                D[ms] += g * g * D[sl]
                D[sl] = 1.0
                for e in self._inc_e[self._inc_ptr[sl]:self._inc_ptr[sl + 1]]:
                    if Ea[e] == sl:
                        Ea[e] = ms
                    else:
                        Eb[e] = ms
                    N[e] *= g
                mark[ms] = mark[sl] = True

        A = sps.coo_matrix((np.concatenate([D, N, N]),
                            (np.concatenate([np.arange(n), Ea, Eb]),
                             np.concatenate([np.arange(n), Eb, Ea]))), shape=(n, n)).tocsc()
        U = splu(A).solve(B)
        if mfc:
            for sl, ms, g in mfc:
                U[sl] = g * U[ms]
        return U


def _median_level(U, vert_area):
    """Value of U at which the sorted vertices accumulate half of the total area."""
    order = np.argsort(U, kind="stable")
    cum = np.cumsum(vert_area[order])
    k = np.searchsorted(cum, vert_area.sum() / 2.0, side="right")
    return U[order[min(k, len(U) - 1)]]


def _crossing(U, U0, Ea, Eb):
    return (U[Ea] - U0) * (U[Eb] - U0) <= 0


def _extreme_pair(P, Ea, Eb, sel, axis):
    """First-found argmax/argmin of coordinate ``axis`` over the endpoints of the selected edges."""
    idx = np.nonzero(sel)[0]
    if len(idx) == 0:
        raise ValueError("meshparam: no edge crosses the great circle (is the mesh a closed sphere?)")
    cand = np.empty(2 * len(idx), np.int64)
    cand[0::2], cand[1::2] = Ea[idx], Eb[idx]     # visiting order of the C loop: a then b per edge
    c = P[cand, axis]
    return int(cand[np.argmax(c)]), int(cand[np.argmin(c)])   # argmax/argmin return the first


def _mfc(U, U0, Ea, Eb):
    out = []
    for i in np.nonzero(_crossing(U, U0, Ea, Eb))[0]:
        a, b = Ea[i], Eb[i]
        sl, ms = (b, a) if abs(U[a] - U0) > abs(U[b] - U0) else (a, b)
        t = (U[sl] - U0) / (U[sl] - U[ms])
        out.append((int(sl), int(ms), t / (t - 1)))
    return out


def _angle_from_laplace(u):
    """Harmonic value u in [-1, 1] -> polar angle in [0, pi].

    The binary tabulates the inverse of  u(theta) = (1 - t) / (1 + t),  t = tan(theta / 2) ** 0.39
    (a function that is steeper than linear near the poles, flatter near the equator) and
    interpolates linearly. The inverse is closed-form: theta = 2 atan(((1 - u) / (1 + u)) ** (1 / 0.39)).
    """
    u = np.clip(u, -1.0, 1.0)
    with np.errstate(divide="ignore"):
        t = ((1.0 - u) / (1.0 + u)) ** (1.0 / _EXPONENT)     # u = -1 -> inf -> theta = pi
    return 2.0 * np.arctan(t)


def spherical_parametrisation(V, F):
    V = np.asarray(V, dtype=np.float64)
    F = np.asarray(F, dtype=np.int64)
    S = _Solver(V, F)
    Ea, Eb = S.Ea, S.Eb
    area_t = _tri_areas(V, F)
    vert_area = np.zeros(len(V))
    for k in range(3):
        np.add.at(vert_area, F[:, k], area_t / 3.0)
    mn, mx = V.min(0), V.max(0)
    centre = (mx + mn) / 2

    # 1. X great circle
    ixmax, ixmin = int(np.argmax(V[:, 0])), int(np.argmin(V[:, 0]))
    X = S.solve([ixmax, ixmin], [1.0, -1.0])
    X0 = _median_level(X, vert_area)
    # 2. Z great circle
    close = (mx[1] - mn[1]) * 0.1
    sel = _crossing(X, X0, Ea, Eb) & (np.abs(V[Ea, 1] - centre[1]) < close)
    izmax, izmin = _extreme_pair(V, Ea, Eb, sel, 2)
    Z = S.solve([izmax, izmin], [1.0, -1.0])
    Z0 = _median_level(Z, vert_area)
    # 3. Y great circle
    iymax, iymin = _extreme_pair(V, Ea, Eb, _crossing(X, X0, Ea, Eb) & _crossing(Z, Z0, Ea, Eb), 1)
    Y = S.solve([iymax, iymin], [1.0, -1.0])
    Y0 = _median_level(Y, vert_area)
    # 4. X, Z antipodal pairs
    cy, cz, cx = _crossing(Y, Y0, Ea, Eb), _crossing(Z, Z0, Ea, Eb), _crossing(X, X0, Ea, Eb)
    ixmax, ixmin = _extreme_pair(V, Ea, Eb, cy & cz, 0)
    izmax, izmin = _extreme_pair(V, Ea, Eb, cx & cy, 2)
    # 5. final coordinates: Dirichlet poles + zero on the great circle
    mX, mY, mZ = _mfc(X, X0, Ea, Eb), _mfc(Y, Y0, Ea, Eb), _mfc(Z, Z0, Ea, Eb)
    Xf = S.solve([ixmax, ixmin], [1.0, -1.0], mX)
    Yf = S.solve([iymax, iymin], [1.0, -1.0], mY)
    Zf = S.solve([izmax, izmin], [1.0, -1.0], mZ)

    # 6. sphere
    P = np.cos(np.stack([_angle_from_laplace(np.clip(c, -1, 1)) for c in (Xf, Yf, Zf)], axis=1))
    P /= np.linalg.norm(P, axis=1)[:, None]
    R = np.sqrt(area_t.sum() / 3.0 / np.pi)
    P = P * np.array([-1.0, 1.0, -1.0]) * R
    return P + centre
