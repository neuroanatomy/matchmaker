"""Joint, fold-free optimisation of a whole developmental trajectory.

Instead of composing independent pairwise matches (whose inversion and composition are the main
source of folded triangles), every subject is mapped from the oldest subject's sphere and all maps
are optimised together.

Unknowns: for each subject k >= 1 a map phi_k from seq[0]'s sphere to subject k's sphere,
parameterised as in matchmesh (S0 + a combination of K Laplacian eigenvectors of seq[0]'s mesh,
renormalised to the unit sphere). Frame V_k is subject k's native surface sampled at phi_k
(matchmesh's grid projection); V_0 is seq[0]'s own native mesh and stays fixed.

    J = sum_k [ ws |L phi_k|^2 + wd |L (phi_k - S0)|^2 ]       per-frame terms of matchmesh
      + wp * sum_k Dirichlet(V_k - V_{k-1})                      pair energy, both ends free
      + wa * sum_j Dirichlet(V_{j-1} - 2 V_j + V_{j+1})          optional temporal smoothness
      + w_bar * sum_k Barrier(phi_k)                             fold-free term (matchmaker.untangle)

Landmarks only enter through the starting guess (the morph chain); they are not enforced.
See docs/34.invertible-merge.md and invertible/README.md for the experiments behind the defaults.
"""
import importlib.util
from pathlib import Path

import igl
import numpy as np
import scipy.sparse
import scipy.sparse.csgraph
from scipy.optimize import fmin_l_bfgs_b
from scipy.sparse.linalg import eigsh

from .untangle import Barrier

_GRIDS = ("xg_nat1", "yg_nat1", "zg_nat1", "xg_nat2", "yg_nat2", "zg_nat2")
DEFAULT_K = 300
DEFAULT_W_BAR = 0.01
EPS_SCHEDULE = (0.1, 0.03, 0.01)


def _load_matchmesh():
    """A private module instance, so its module-level globals do not leak between calls."""
    path = Path(__file__).parent / "matchmesh.py"
    spec = importlib.util.spec_from_file_location(f"matchmesh_joint_{id(object())}", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _dirichlet(L, D):
    LD = L.dot(D)
    return float((D * LD).sum()), 2 * LD


def optimise_joint(spheres, faces, native_V, V0, *, K=DEFAULT_K, w_bar=DEFAULT_W_BAR,
                   ws=1.0, wd=10.0, wp=1.0, wa=0.0, start=None,
                   maxiter=100000, progress=None, log=print):
    """Optimise the maps of seq[1:] jointly.

    spheres   — [S_0, S_1, ...]: each subject's rotated annotation sphere (S_0 owns the topology)
    faces     — [F_0, F_1, ...]
    native_V  — [V_0, V_1, ...]: each subject's native surface, same vertex order as its sphere
    V0        — seq[0]'s native surface (float64)
    start     — list of m spheres in seq[0]'s topology (the initial guess), or None = identity

    Returns (spheres_out, frames): m optimised spheres and m+1 frames [V_0, V_1, ...] in seq[0]'s
    topology, plus a dict of energy terms and fold counts.
    """
    mm = _load_matchmesh()
    m = len(spheres) - 1
    S0 = np.asarray(spheres[0], dtype=np.float64)
    F0 = np.asarray(faces[0])
    V0 = np.asarray(V0, dtype=np.float64)

    A = igl.adjacency_matrix(F0)
    L = scipy.sparse.csgraph.laplacian(A).astype(float).tocsc()
    _, E = eigsh(L, K, sigma=0, which="LM")
    mm.k, mm.L, mm.evecs, mm.Smov, mm.Fmov = K, L, E, S0, F0
    bar = Barrier(S0, F0)

    grids = {}
    for k in range(1, m + 1):
        mm.Sref = np.asarray(spheres[k], dtype=np.float64)
        mm.Fref = faces[k]
        mm.Vref = np.asarray(native_V[k], dtype=np.float64)
        mm.create_ref_grids()
        grids[k] = [getattr(mm, g) for g in _GRIDS]

    def use(k):
        for g, v in zip(_GRIDS, grids[k]):
            setattr(mm, g, v)

    nK = 3 * K

    def objective(x, wb):
        Vs, caches, fw, g_sph = [V0], [None], [None], [None]
        E_s = E_d = 0.0
        for k in range(1, m + 1):
            sph, pre, nrm = mm.sphere_fwd(x[(k - 1) * nK:k * nK])
            use(k)
            V, cache = mm.project_fwd(sph)
            Vs.append(V)
            caches.append(cache)
            fw.append((sph, pre, nrm))
            es, gs = mm.smooth_energy_grad(sph)
            ed, gd = mm.deformation_smooth_energy_grad(sph)
            E_s += es
            E_d += ed
            g_sph.append(ws * gs + wd * gd)
        gV = [np.zeros_like(V0) for _ in range(m + 1)]
        E_pair = E_acc = 0.0
        for k in range(1, m + 1):
            e, g = _dirichlet(L, Vs[k] - Vs[k - 1])
            E_pair += e
            gV[k] += wp * g
            gV[k - 1] -= wp * g
        if wa > 0:
            for j in range(1, m):
                e, g = _dirichlet(L, Vs[j - 1] - 2 * Vs[j] + Vs[j + 1])
                E_acc += e
                gV[j - 1] += wa * g
                gV[j] -= 2 * wa * g
                gV[j + 1] += wa * g
        J = ws * E_s + wd * E_d + wp * E_pair + wa * E_acc
        Etot, grads = J, []
        for k in range(1, m + 1):
            sph, pre, nrm = fw[k]
            use(k)
            g = g_sph[k] + mm.project_bwd(gV[k], caches[k])
            if wb > 0:
                eb, gb = bar.value_grad(sph)
                Etot += wb * eb
                g = g + wb * gb
            grads.append(mm.sphere_bwd(g, pre, nrm))
        return Etot, np.concatenate(grads), dict(J=J, E_smooth=E_s, E_def=E_d, E_pair=E_pair, E_acc=E_acc)

    def to_x(sphs):
        cs = []
        for S in sphs:
            d = np.asarray(S, dtype=np.float64) - S0
            cs.append(np.concatenate([d[:, 0].dot(E), d[:, 1].dot(E), d[:, 2].dot(E)]))
        return np.concatenate(cs)

    def to_sph(x):
        return [mm.sphere(x[(k - 1) * nK:k * nK]) for k in range(1, m + 1)]

    if start is None:
        start = [S0.copy() for _ in range(m)]
    x = to_x(start)

    schedule = EPS_SCHEDULE if w_bar > 0 else (0.1,)
    total_iters = [0]
    for si, eps in enumerate(schedule):
        bar.eps = eps
        last = [float("nan")]

        def fg(v):
            Ev, g = objective(v, w_bar)[:2]
            last[0] = Ev
            return Ev, g

        def tick(_xk):
            total_iters[0] += 1
            if progress and total_iters[0] % 20 == 0:
                # asymptotic: never reaches 1, the caller emits 1.0 when done
                progress(1.0 - 1.0 / (1.0 + total_iters[0] / 400.0))
            if total_iters[0] % 200 == 0:
                log(f"joint eps={eps} it={total_iters[0]} E={last[0]:.1f}")

        x, _, d = fmin_l_bfgs_b(fg, x, callback=tick, maxiter=maxiter, maxfun=int(1.5 * maxiter))
        log(f"joint eps={eps}: folds={[bar.n_folds(S) for S in to_sph(x)]} nit={d['nit']} warn={d['warnflag']}")
        if w_bar == 0:
            break

    sph_out = to_sph(x)
    frames = [V0]
    for k, S in enumerate(sph_out, start=1):
        use(k)
        frames.append(mm.project(S))
    _, _, terms = objective(x, 0.0)
    terms["folds"] = [bar.n_folds(S) for S in sph_out]
    return sph_out, frames, terms
