"""Polymobius morph: diffeomorphic alternative to the Beier–Neely morph (pipeline.run_morph(method="polymobius")).

φ = Exp(v)∘G. MobiusTransfo: one Möbius map exp(L), L = [[skew(w), c], [cᵀ, 0]]. PolymobiusTransfo: global Möbius G, then
the flow of v(x) = Σᵢ Kᵢ(x)·(Wᵢ×x + Cᵢ − (Cᵢ·x)x), node generators blended with normalised Gaussian kernels, integrated by
an explicit Runge–Kutta scheme with reprojection on the sphere. Fitting: global_fit → local_fit → refinement_fit; the
refinement is scipy L-BFGS-B with an exact hand-written gradient (reverse mode through the RK stages and the kernels).
Never folds and has an exact inverse G⁻¹∘Exp(−v).
"""
import os

import igl
import numpy as np
from scipy.linalg import expm
from scipy.optimize import least_squares, minimize
from scipy.spatial.transform import Rotation


def unit(X):
    return X / np.linalg.norm(X, axis=-1, keepdims=True)


def geod(A, B):
    return np.arccos(np.clip(np.sum(A * B, -1), -1, 1))


RK = {1: ([[]], [1.0]), 2: ([[], [0.5]], [0.0, 1.0]), 4: ([[], [0.5], [0, 0.5], [0, 0, 1]], [1 / 6, 1 / 3, 1 / 3, 1 / 6])}


def field(w, c, X):
    return np.cross(w, X) + c - np.sum(X * c, -1, keepdims=True) * X


def _unit_vjp(Z, g):
    n = np.linalg.norm(Z, axis=1, keepdims=True)
    y = Z / n
    return (g - np.sum(g * y, 1, keepdims=True) * y) / n


def arc_residual(X, Q):
    """X − Q rescaled so that its length is the geodesic distance (smooth at 0)."""

    d = X - Q
    ch = np.linalg.norm(d, axis=1, keepdims=True)

    return d * np.where(ch > 1e-12, 2 * np.arcsin(np.minimum(ch / 2, 1)) / np.maximum(ch, 1e-12), 1.0)


def fit_mobius(P, Q, n, full=False, mu=0.0, init=None):
    """Least-squares Möbius transform mapping P onto Q (geodesic residuals), started from `init` (a MobiusTransfo)
    or, if None, from the Kabsch rotation. 4 dof (full=False): rotation w + boost c = s·n (isotropic scale about n);
    6 dof: free c, with c⊥n ridge-penalised by mu. Returns a MobiusTransfo."""

    if init is None:
        U, _, Vt = np.linalg.svd(P.T @ Q)
        D = np.diag([1, 1, np.sign(np.linalg.det(Vt.T @ U.T))])
        w0, c0 = Rotation.from_matrix(Vt.T @ D @ U.T).as_rotvec(), np.zeros(3)
    else:
        w0, c0 = init.w, init.c
    if full:
        r = lambda th: np.r_[arc_residual(MobiusTransfo(th[:3], th[3:])(P), Q).ravel(), np.sqrt(mu) * (th[3:] - th[3:] @ n * n)]
        th = least_squares(r, np.r_[w0, c0]).x
        return MobiusTransfo(th[:3], th[3:])
    th = least_squares(lambda th: arc_residual(MobiusTransfo(th[:3], th[3] * n)(P), Q).ravel(), np.r_[w0, c0 @ n]).x

    return MobiusTransfo(th[:3], th[3] * n)


def sigma_silverman(pts):

    iqr = np.mean(np.quantile(pts, .75, axis=0) - np.quantile(pts, .25, axis=0))
    std = np.mean(np.std(pts, axis=0))

    return 0.9 * min(std, iqr / 1.349) * len(pts) ** (-1 / 5)


class MobiusTransfo:
    """Möbius transform of the sphere (orientation-preserving conformal map), as a Lorentz transform exp(L) acting on
    (x, 1), L = [[skew(w), c], [cᵀ, 0]]: w = rotation vector, c = boost (c ∥ x: isotropic scale about x).
    Its velocity (generator) is v(x) = w×x + c − (c·x)x; the inverse is exp(−L)."""

    def __init__(self, w=np.zeros(3), c=np.zeros(3)):
        self.w, self.c = np.asarray(w, float), np.asarray(c, float)

    def generator(self):
        (a, b, c), L = self.w, np.zeros((4, 4))
        L[:3, :3] = [[0, -c, b], [c, 0, -a], [-b, a, 0]]
        L[:3, 3] = L[3, :3] = self.c
        return L

    def matrix(self):
        return expm(self.generator())

    def velocity(self, X):
        return field(self.w, self.c, X)

    def transform(self, X):
        X = np.atleast_2d(X)
        H = np.c_[X, np.ones(len(X))] @ self.matrix().T
        return unit(H[:, :3] / H[:, 3:])

    __call__ = transform

    def inverse(self, Y):
        return self.invert()(Y)

    def invert(self):
        return MobiusTransfo(-self.w, -self.c)


class PolymobiusTransfo:
    """φ = Exp(v)∘G on the unit sphere. G: global MobiusTransfo. v(x) = Σᵢ Kᵢ(x)·ξ(Wᵢ, Cᵢ)(x): node generators blended
    with normalised Gaussian kernels (width sqrt(σᵢ² + (β·D(x))²), D = smooth distance to the nearest node, plus a
    background weight pulling v to 0), integrated over `steps` steps of Euler (rk=1), midpoint (rk=2) or RK4 (rk=4)."""

    def __init__(self, beta=1.0, weight_bg=0.1, steps=8, ldof=4, rk=4):
        """ldof: node generators with 4 dof (rotation + boost along the node) or 6 (full Möbius)."""
        self.beta, self.weight_bg, self.steps, self.ldof, self.rk = beta, weight_bg, steps, ldof, rk

    def set_params(self, G, centres=np.zeros((0, 3)), W=np.zeros((0, 3)), C=np.zeros((0, 3)), sig_i=np.zeros(0)):
        """G: global MobiusTransfo; node i: centre, generator (W[i], C[i]), width sig_i[i]. No nodes → φ = G."""
        self.G, self.centres, self.W, self.C, self.sig_i = G, centres, W, C, sig_i
        self.sig = float(np.median(sig_i)) if len(sig_i) else 0.0
        return self

    def node(self, i):
        return MobiusTransfo(self.W[i], self.C[i])

    def _parts(self, d):
        tau = self.sig / 4
        z = -d / tau
        zm = z.max(1, keepdims=True)
        e = np.exp(z - zm)
        se = e.sum(1, keepdims=True)
        p = e / se
        m = np.maximum(-tau * (zm + np.log(se))[:, 0], 0)
        far = (self.beta * m) ** 2
        near = p @ self.sig_i
        return p, m, far, near, np.sqrt(near ** 2 + far), self.sig_i[None] ** 2 + far[:, None]

    def _kernel(self, X):
        r = np.sqrt(((X[:, None] - self.centres[None]) ** 2).sum(-1) + 1e-12)
        d = 2 * np.arcsin(np.minimum(r / 2, 1))
        p, m, far, near, s, S2 = self._parts(d)
        k = np.exp(-d ** 2 / (2 * S2))
        Z = k.sum(1) + self.weight_bg * np.sqrt(2 * np.pi) * s
        return dict(r=r, d=d, p=p, m=m, near=near, s=s, S2=S2, k=k, Z=Z, K=k / Z[:, None])

    def _widths(self, d):
        _, _, _, _, s, S2 = self._parts(d)
        return np.sqrt(S2), s

    def sigma_map(self, d):
        return self._widths(d)[1]

    def weights(self, X):
        return self._kernel(X)["K"]

    def _vel(self, X, W, C):
        K = self._kernel(X)["K"]
        return field(K @ W, K @ C, X)

    def velocity(self, X):
        return self._vel(X, self.W, self.C)

    def _vel_vjp(self, X, W, C, g):
        """Gradients of Σⱼ gⱼ·v(Xⱼ) w.r.t. X, W, C."""
        q = self._kernel(X)
        K, k, Z, d, p, S2, s, near, m, r = (q[n] for n in ("K", "k", "Z", "d", "p", "S2", "s", "near", "m", "r"))
        KW, KC, xg = K @ W, K @ C, np.sum(X * g, 1)
        gX = np.cross(g, KW) - xg[:, None] * KC - np.sum(KC * X, 1, keepdims=True) * g
        xcg = np.cross(X, g)
        a = xcg @ W.T + g @ C.T - (X @ C.T) * xg[:, None]
        L = np.sum(K * a, 1)
        gk = (a - L[:, None]) / Z[:, None]
        gs = -L / Z * self.weight_bg * np.sqrt(2 * np.pi)
        gfar = np.sum(gk * k * d ** 2 / (2 * S2 ** 2), 1) + gs / (2 * s)
        tau = self.sig / 4
        gd = (-gk * k * d / S2 - (gs * near / s)[:, None] * p * (self.sig_i[None] - near[:, None]) / tau
              + (gfar * 2 * self.beta ** 2 * m)[:, None] * p)
        coef = gd * 2 / np.sqrt(np.maximum(4 - r ** 2, 1e-12)) / r
        gX += coef.sum(1)[:, None] * X - coef @ self.centres
        return gX, K.T @ xcg, K.T @ (g - xg[:, None] * X)

    def _step(self, X, W, C, h):
        A, b = RK[self.rk]
        ks, Zs = [], []
        for i in range(len(b)):
            Z = None if i == 0 else X + h * sum(A[i][l] * ks[l] for l in range(i))
            Zs.append(Z)
            ks.append(self._vel(X if i == 0 else unit(Z), W, C))
        Zn = X + h * sum(bi * ki for bi, ki in zip(b, ks))
        return unit(Zn), Zs, Zn

    def _step_vjp(self, X, Zs, Zn, W, C, h, g):
        A, b = RK[self.rk]
        gZn = _unit_vjp(Zn, g)
        gX, gW, gC = gZn.copy(), 0, 0
        gk = [h * bi * gZn for bi in b]
        for i in reversed(range(len(b))):
            gY, gWi, gCi = self._vel_vjp(X if i == 0 else unit(Zs[i]), W, C, gk[i])
            gW, gC = gW + gWi, gC + gCi
            if i == 0:
                gX += gY
            else:
                gZ = _unit_vjp(Zs[i], gY)
                gX += gZ
                for l in range(i):
                    if A[i][l]:
                        gk[l] = gk[l] + h * A[i][l] * gZ
        return gX, gW, gC

    def flow(self, X, t=1.0, path=False):
        """Points after Exp(t·v); path=True: all intermediate positions, shape (steps + 1, n, 3)."""
        out = [X]
        for _ in range(self.steps if len(self.centres) else 0):
            X = self._step(X, self.W, self.C, t / self.steps)[0]
            out.append(X)
        return (np.stack(out + [X] * (self.steps + 1 - len(out)))) if path else X

    def transform(self, X):
        return self.flow(self.G(unit(X)))

    __call__ = transform

    def inverse(self, Y):
        return self.G.inverse(self.flow(unit(Y), -1.0))


def identity():
    return PolymobiusTransfo().set_params(MobiusTransfo())


def global_fit(pairs, tr=None, gdof=4, mu=0.0):
    """Global estimation: G (rotation + boost about the centroid direction, or full Möbius if gdof = 6, the boost ⊥ the
    centroid direction being ridge-penalised by mu) fitted on all points, started from tr's G (default: Kabsch
    rotation). Returns a PolymobiusTransfo without nodes (φ = G)."""

    P = np.concatenate([p for p, _ in pairs.values()])
    Q = np.concatenate([q for _, q in pairs.values()])
    return PolymobiusTransfo().set_params(fit_mobius(P, Q, unit(P.mean(0)), gdof == 6, mu, init=None if tr is None else tr.G))


def make_nodes(pairs, G, sigma="lines", alpha=0.5):
    """Nodes = all ref line points after G; σᵢ: 'lines' = α·(distance to the nearest other line), 'silverman',
    or a float. Returns centres, line index per node, σᵢ."""

    centres = np.concatenate([G(p) for p, _ in pairs.values()])
    lid = np.concatenate([np.full(len(p), li) for li, (p, _) in enumerate(pairs.values())])
    if sigma == "lines" and len(pairs) > 1:
        D = geod(centres[:, None], centres[None])
        D[lid[:, None] == lid[None]] = np.inf
        sig_i = alpha * D.min(1)
    elif sigma in ("lines", "silverman"):
        sig_i = np.full(len(centres), sigma_silverman(centres))
    else:
        sig_i = np.full(len(centres), float(sigma))
    return centres, lid, sig_i


def local_fit(pairs, tr=None, k=1, sigma="lines", beta=1.0, weight_bg=0.1, steps=8, alpha=0.5, ldof=4, mu=1e-4, rk=4):
    """Local estimation on top of tr's G (default: identity): each node transform θᵢ fitted independently on its ±k
    neighbours along its own line (no flow). Returns a new PolymobiusTransfo."""

    G = (tr or identity()).G
    centres, lid, sig_i = make_nodes(pairs, G, sigma, alpha)
    W, C = np.zeros((len(centres), 3)), np.zeros((len(centres), 3))
    o = 0
    for p, q in pairs.values():
        p = centres[o:o + len(q)]
        for i in range(len(p)):
            j = slice(max(0, i - k), i + k + 1)
            M = fit_mobius(p[j], q[j], p[i], ldof == 6, mu)
            W[o + i], C[o + i] = M.w, M.c
        o += len(q)
    return PolymobiusTransfo(beta, weight_bg, steps, ldof, rk).set_params(G, centres, W, C, sig_i)


def dist_energy(X, Q, wl):
    """Weighted sum of squared geodesic distances and its gradient w.r.t. X."""
    D = X - Q
    r = np.sqrt((D ** 2).sum(1) + 1e-24)
    arc = 2 * np.arcsin(np.minimum(r / 2, 1))
    return np.sum(wl * arc ** 2), (wl * 2 * arc * 2 / np.sqrt(np.maximum(4 - r ** 2, 1e-12)) / r)[:, None] * D


def prior_energy(W, S, W0, S0):
    """Mean squared distance to the starting θ and its gradients w.r.t. W, S."""
    n = len(W)
    return (np.sum((W - W0) ** 2) + np.sum((S - S0) ** 2)) / n, 2 * (W - W0) / n, 2 * (S - S0) / n


def refinement_fit(pairs, tr=None, lam=0.0, iters=100, dof=None, log=None, sigma="lines", beta=1.0, weight_bg=0.1, steps=8, alpha=0.5, ldof=4, rk=4, progress=None):
    """Joint refinement: all θᵢ re-optimised together through the integrated flow by L-BFGS-B (exact gradient by
    reverse mode through the RK stages), starting from tr (normally the local fit), on (1−λ)·dist_energy + λ·prior_energy
    (prior only computed if λ > 0). G, nodes and σ stay fixed. If tr has no nodes (default: identity), nodes are created
    on top of its G with θ = 0 (the remaining arguments are then used). dof: node generators optimised with 4 dof (boost
    along the node) or 6 (free boost); default tr.ldof. log: list receiving (iteration, energy) at each evaluation.
    progress: called with the fraction of iters done.
    Returns a new PolymobiusTransfo; tr itself if λ = 1 or iters = 0."""

    tr = tr or identity()
    if not len(tr.centres):
        centres, _, sig_i = make_nodes(pairs, tr.G, sigma, alpha)
        z = np.zeros((len(centres), 3))
        tr = PolymobiusTransfo(beta, weight_bg, steps, ldof, rk).set_params(tr.G, centres, z, z, sig_i)
    if lam >= 1 or iters <= 0:
        return tr
    Q = np.concatenate([q for _, q in pairs.values()])
    wl = np.concatenate([np.full(len(p), 1 / (len(p) * len(pairs))) for p, _ in pairs.values()])
    Ct, n, full = tr.centres, len(tr.centres), (dof or tr.ldof) == 6
    x0 = np.r_[tr.W.ravel(), (tr.C if full else np.sum(tr.C * Ct, 1)).ravel()]
    split = lambda x: (x[:3 * n].reshape(n, 3), x[3 * n:].reshape(n, 3) if full else x[3 * n:])
    W0, S0 = split(x0)
    it = [0]

    def fun(x):
        W, S = split(x)
        C, h, X, tape = S if full else S[:, None] * Ct, 1 / tr.steps, Ct, []
        for _ in range(tr.steps):
            Xn, Zs, Zn = tr._step(X, W, C, h)
            tape.append((X, Zs, Zn))
            X = Xn
        E, g = dist_energy(X, Q, wl)
        gW, gC = 0, 0
        for X, Zs, Zn in reversed(tape):
            g, gWs, gCs = tr._step_vjp(X, Zs, Zn, W, C, h, g)
            gW, gC = gW + gWs, gC + gCs
        gS = gC if full else np.sum(gC * Ct, 1)
        if lam > 0:
            P, pW, pS = prior_energy(W, S, W0, S0)
            E, gW, gS = (1 - lam) * E + lam * P, (1 - lam) * gW + lam * pW, (1 - lam) * gS + lam * pS
        if log is not None:
            log.append((it[0], E))
        return E, np.r_[gW.ravel(), np.ravel(gS)]

    def count(_):
        it[0] += 1
        if progress:
            progress(it[0] / iters)

    x = minimize(fun, x0, jac=True, method="L-BFGS-B", callback=count,
                 options=dict(maxiter=iters, maxcor=100, ftol=1e-15, gtol=1e-12)).x
    W, S = split(x)
    return (PolymobiusTransfo(tr.beta, tr.weight_bg, tr.steps, 6 if full else 4, tr.rk)
            .set_params(tr.G, Ct, W, S if full else S[:, None] * Ct, tr.sig_i))


# ── matchmaker glue ──────────────────────────────────────────────────────────

def ae2sphere(U):
    b = np.linalg.norm(U, axis=1)
    s = np.where(b < 1e-10, 1.0, np.sin(b) / np.maximum(b, 1e-10))
    return np.c_[U[:, 0] * s, U[:, 1] * s, np.cos(b)]


def sphere2ae(X):
    X = unit(X)
    b = np.arccos(np.clip(X[:, 2], -1, 1))
    phi = np.arctan2(X[:, 1], X[:, 0])
    return np.c_[b * np.cos(phi), b * np.sin(phi)]


def read_rotation(path):
    """rotation.txt (3×3 or 4×4) → 3×3 matrix R, applied as X @ R (same convention as morph.js rotateVertsVR)."""
    if not path:
        return np.eye(3)
    a = np.array(open(path).read().split(), float)
    return a[:16].reshape(4, 4)[:3, :3] if len(a) >= 16 else a[:9].reshape(3, 3)


def sulci_lines(sulci, R=np.eye(3), steps=16):
    """sulci.json content → {name: (n, 3) unit vectors}: control points rotated by R (as in morph.js
    sulciToSbnLinesVR), each Bezier segment sampled at `steps` parameters in the AE plane."""
    rot = lambda u: sphere2ae(ae2sphere(np.array([u], float)) @ R)[0]
    t = np.linspace(0, 1, steps, endpoint=False)[:, None]
    lines = {}
    for r in sulci:
        a0 = r.get("path0") or []
        if len(a0) < 2:
            continue
        pts = []
        for a, b in zip(a0[:-1], a0[1:]):
            P0, P1 = rot([a["px"], a["py"]]), rot([a["px"] + a["ox"], a["py"] + a["oy"]])
            P2, P3 = rot([b["px"] + b["ix"], b["py"] + b["iy"]]), rot([b["px"], b["py"]])
            pts.append((1 - t) ** 3 * P0 + 3 * (1 - t) ** 2 * t * P1 + 3 * (1 - t) * t ** 2 * P2 + t ** 3 * P3)
        pts.append(P3[None])
        lines[r["name"]] = ae2sphere(np.concatenate(pts))
    return lines


def arclen(P):
    return np.r_[0, np.cumsum(geod(P[:-1], P[1:]))]


def resample(P, n):
    s = arclen(P)
    t = np.linspace(0, s[-1], n)
    return unit(np.stack([np.interp(t, s, P[:, k]) for k in range(3)], 1))


def pair_lines(ref, mov, spacing=0.03):
    """Lines paired by name (direction matters), both resampled to the same number of arc-length-uniform points."""
    out = {}
    for name in ref:
        if name in mov:
            n = max(2, int(round(min(arclen(ref[name])[-1], arclen(mov[name])[-1]) / spacing)) + 1)
            out[name] = (resample(ref[name], n), resample(mov[name], n))
    return out


def run_morph(ref_sphere_path, sulci_ref, sulci_mov, out_dir, *, rot_ref_path=None, rot_mov_path=None,
              untangle=True, progress=None, spacing=0.03, iters=100, chunk=20000):
    """Same contract as pipeline.run_morph (morph.sphere.ply in the rotRef frame, ref sphere mapped onto the mov
    lines): global_fit → local_fit → refinement_fit, then the dense map evaluated on the ref sphere vertices."""
    from .pipeline import _read_ply
    from .untangle import count_folds, untangle as _untangle

    emit = progress or (lambda p: None)
    os.makedirs(out_dir, exist_ok=True)
    morph_path = os.path.join(str(out_dir), "morph.sphere.ply")
    V, F = _read_ply(ref_sphere_path)
    R_ref, R_mov = read_rotation(rot_ref_path), read_rotation(rot_mov_path)
    V = unit(np.asarray(V, float)) @ R_ref
    pairs = pair_lines(sulci_lines(sulci_ref, R_ref), sulci_lines(sulci_mov, R_mov), spacing)
    if not pairs:
        raise ValueError("no line name shared by sulci_ref and sulci_mov")
    emit(0.05)
    tr = local_fit(pairs, global_fit(pairs))
    emit(0.1)
    tr = refinement_fit(pairs, tr, iters=iters, progress=lambda f: emit(0.1 + 0.7 * f))
    morphed = []
    for i in range(0, len(V), chunk):
        morphed.append(tr(V[i:i + chunk]))
        emit(0.8 + 0.15 * min(1, (i + chunk) / len(V)))
    morphed = np.concatenate(morphed).astype(np.float32)
    folds_before = folds_after = count_folds(morphed, F)
    if untangle and folds_before:
        morphed, info = _untangle(morphed, F)
        morphed, folds_after = morphed.astype(np.float32), info["folds_after"]
    igl.write_triangle_mesh(morph_path, morphed, F)
    emit(1.0)
    return {"morph_sphere_path": morph_path, "folds_before": folds_before, "folds_after": folds_after}
