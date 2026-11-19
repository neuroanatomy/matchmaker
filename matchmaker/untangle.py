"""Fold-free (untangled) spherical maps.

A triangle (a, b, c) of unit-sphere vertices is *folded* when det(a, b, c) has the opposite sign
to the majority of the mesh. A sphere map with no folded triangle is a true embedding.

The method is the regularised-determinant barrier of Garanzha et al., "Foldover-free maps in 50
lines of code" (SIGGRAPH 2021), adapted to the unit sphere: the signed area of a spherical
triangle (edge cross product dotted with the outward centroid direction) plays the role of
det J. It stays finite for flipped triangles, so optimisation can start from a tangled map.

Per-triangle energy   f = tr(G0^-1 G) / (2 chi(d)),   d = A / A0,
                      chi(d) = (d + sqrt(d^2 + eps^2)) / 2

with G, G0 the current / rest Gram matrices of the two edge vectors and A, A0 the current / rest
signed areas. chi -> 0 as d -> 0+, so f blows up as a triangle degenerates and pushes inverted
triangles back. eps is lowered progressively (continuation).

Public API
    count_folds(v, f)            folded-triangle count
    Barrier(S0, F)               barrier value + gradient, for use inside an optimiser
    untangle(x0, F)              post-hoc untangling of a finished sphere map
Pure numpy/scipy: gradients are analytic (checked against finite differences in the tests).
"""
import numpy as np
from scipy.optimize import fmin_l_bfgs_b


def signed_vol(v, f):
    """det(a, b, c) per triangle."""
    return np.einsum("ij,ij->i", v[f[:, 0]], np.cross(v[f[:, 1]], v[f[:, 2]]))


def orientation(v, f):
    """+1 or -1: the sign carried by the majority of triangles."""
    d = signed_vol(v, f)
    return 1 if (d > 0).sum() >= (d < 0).sum() else -1


def _unit(v):
    v = np.asarray(v, dtype=np.float64)
    return v / np.linalg.norm(v, axis=1)[:, None]


def count_folds(v, f, s=None):
    v = _unit(v)
    s = orientation(v, f) if s is None else s
    return int(((s * signed_vol(v, f)) <= 0).sum())


def _geom(v, F, s):
    """Gram entries of the edge vectors and the signed spherical area of every triangle."""
    a, b, c = v[F[:, 0]], v[F[:, 1]], v[F[:, 2]]
    e1, e2 = b - a, c - a
    u = a + b + c
    cen = u / np.linalg.norm(u, axis=1)[:, None]
    n = np.cross(e1, e2)
    return (e1 * e1).sum(1), (e1 * e2).sum(1), (e2 * e2).sum(1), 0.5 * s * (n * cen).sum(1), (e1, e2, u, cen, n)


def _energy_grad(v, F, s, r11, r12, r22, A0, det0, eps):
    """Sum of per-triangle barrier energies and its gradient wrt the vertices v (n x 3)."""
    g11, g12, g22, A, (e1, e2, u, cen, n) = _geom(v, F, s)
    tr = (r22 * g11 - 2 * r12 * g12 + r11 * g22) / det0
    d = A / A0
    root = np.sqrt(d * d + eps * eps)
    chi = 0.5 * (d + root)
    E = tr / (2 * chi)

    dE_dtr = 1.0 / (2 * chi)
    dE_dd = -tr / (2 * chi ** 2) * 0.5 * (1 + d / root)
    dE_dA = dE_dd / A0

    # tr term -> edge vectors
    G1 = dE_dtr[:, None] * (2 * r22[:, None] * e1 - 2 * r12[:, None] * e2) / det0[:, None]
    G2 = dE_dtr[:, None] * (-2 * r12[:, None] * e1 + 2 * r11[:, None] * e2) / det0[:, None]
    # area term: A = 0.5 s n . cen
    w = 0.5 * s * cen
    G1 = G1 + dE_dA[:, None] * np.cross(e2, w)
    G2 = G2 + dE_dA[:, None] * np.cross(w, e1)
    nu = np.linalg.norm(u, axis=1)[:, None]
    wn = 0.5 * s * n
    Gu = dE_dA[:, None] * (wn - cen * (cen * wn).sum(1)[:, None]) / nu

    grad = np.zeros_like(v)
    for col in range(3):
        np.add.at(grad[:, col], F[:, 0], -(G1[:, col] + G2[:, col]) + Gu[:, col])
        np.add.at(grad[:, col], F[:, 1], G1[:, col] + Gu[:, col])
        np.add.at(grad[:, col], F[:, 2], G2[:, col] + Gu[:, col])
    return float(E.sum()), grad


class Barrier:
    """Fold barrier whose rest shape is the triangulation of the undeformed sphere ``S0``.

    Triangles that are folded or near-degenerate in S0 (the owner's own annotation sphere can
    contain a fold) get a regular (equilateral) rest shape, which keeps the barrier finite.
    """

    def __init__(self, S0, F, eps=0.1):
        self.F = np.asarray(F, dtype=np.int64)
        self.eps = eps
        S0 = _unit(S0)
        g11, g12, g22, A, _ = _geom(S0, self.F, 1.0)
        self.s = 1.0 if (A > 0).sum() >= (A < 0).sum() else -1.0
        sA = self.s * A
        bad = sA <= 0.1 * np.median(sA)
        l2 = 4 * np.median(sA) / np.sqrt(3.0)
        g11 = np.where(bad, l2, g11)
        g22 = np.where(bad, l2, g22)
        g12 = np.where(bad, l2 / 2, g12)
        sA = np.where(bad, np.sqrt(3.0) / 4 * l2, sA)
        self.n_bad_rest = int(bad.sum())
        self.r11, self.r12, self.r22 = g11, g12, g22
        self.A0 = sA
        self.det0 = g11 * g22 - g12 ** 2

    def value_grad(self, sph):
        """(E, dE/dsph) for the vertex positions ``sph`` (n x 3, on the unit sphere)."""
        return _energy_grad(np.asarray(sph, dtype=np.float64), self.F, self.s,
                            self.r11, self.r12, self.r22, self.A0, self.det0, self.eps)

    def n_folds(self, sph):
        return int((_geom(_unit(sph), self.F, self.s)[3] <= 0).sum())


def untangle(x0, F, lam=100.0, eps0=0.1, shrink=0.3, max_outer=12, max_iter=200, verbose=False):
    """Post-hoc untangling. Returns ``(x, info)``; ``x`` keeps the original radii of ``x0`` and is
    returned unchanged when it has no fold.

    The rest shape of each triangle is its own current shape, so only folded regions are forced to
    move; ``lam`` weights a proximity term that keeps everything else in place.
    """
    x0 = np.asarray(x0, dtype=np.float64)
    F = np.asarray(F, dtype=np.int64)
    r0 = np.linalg.norm(x0, axis=1)
    u0 = x0 / r0[:, None]
    s = orientation(u0, F)
    n0 = count_folds(u0, F, s)
    info = dict(folds_before=n0, folds_after=n0, max_disp=0.0, mean_disp=0.0)
    if n0 == 0:
        return x0, info

    r11, r12, r22, A, _ = _geom(u0, F, float(s))
    A0 = np.maximum(np.abs(A), 1e-14)
    det0 = np.maximum(r11 * r22 - r12 ** 2, 1e-28)
    nF = len(F)

    def fun(p, eps):
        P = p.reshape(-1, 3)
        nrm = np.linalg.norm(P, axis=1)[:, None]
        v = P / nrm
        E, g = _energy_grad(v, F, float(s), r11, r12, r22, A0, det0, eps)
        diff = v - u0
        E += lam * nF * (diff ** 2).sum(1).mean()
        g = g + lam * nF * 2 * diff / len(v)
        g = (g - v * (v * g).sum(1)[:, None]) / nrm           # through the normalisation
        return E, g.ravel()

    p = u0.ravel().copy()
    eps = eps0
    v = u0
    nf = n0
    for _ in range(max_outer):
        p, _, _ = fmin_l_bfgs_b(fun, p, args=(eps,), maxiter=max_iter, m=20, pgtol=1e-9, factr=10)
        v = _unit(p.reshape(-1, 3))
        nf = count_folds(v, F, s)
        if verbose:
            print(f"    eps={eps:.1e} folds={nf}")
        if nf == 0 and eps < 1e-2:
            break
        eps *= shrink
    disp = np.linalg.norm(v - u0, axis=1)
    info.update(folds_after=nf, max_disp=float(disp.max()), mean_disp=float(disp.mean()))
    return v * r0[:, None], info
