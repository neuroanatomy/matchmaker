import gzip as gz
import os
import subprocess as sp
import sys
from pathlib import Path

import igl
import numpy as np

from .meshgeometry import curvature_maps, smooth_sphere
from .meshparam import spherical_parametrisation
from .untangle import count_folds as _count_folds, untangle as _untangle

_pkg_dir = Path(__file__).parent
# Python tools (homogeneous.py, matchmesh.py): inside the package (matchmaker/)
_tool_roots = [
    _pkg_dir,
]

# Default weight of the fold barrier in run_match (0 = original matchmesh energy).
DEFAULT_W_BAR = 0.1

# spherize()'s homogeneous.py resampling parameters — fixed for reproducibility
# (see CLAUDE.md "Match Parameters and Reproducibility"); not user-configurable.
_SPHERIZE_N = 5000  # target vertex count
_SPHERIZE_S = 0.3   # alpha
_SPHERIZE_T = 0.5   # tau
_SPHERIZE_A = 25    # aspect-ratio


def _find_tool(name: str) -> str:
    for root in _tool_roots:
        p = root / name
        if p.exists():
            return str(p)
    raise FileNotFoundError(
        f"Tool not found: {name}\nSearched: {[str(r) for r in _tool_roots]}"
    )


def _read_ply(path):
    """Read a PLY file (or .ply.gz) into (V, F) arrays."""
    import tempfile
    path = str(path)
    if path.endswith(".gz"):
        with gz.open(path, "rb") as f:
            data = f.read()
        tmp = tempfile.NamedTemporaryFile(suffix=".ply", delete=False)
        try:
            tmp.write(data); tmp.close()
            V, F = igl.read_triangle_mesh(tmp.name)
        finally:
            os.unlink(tmp.name)
    else:
        V, F = igl.read_triangle_mesh(path)
    return V, F


def euler_characteristic(f) -> int:
    nf = len(f)
    nv = int(f.max()) + 1
    ne = len(igl.edges(f))
    return nv - ne + nf


def spherize(input_path: str, *, out_dir: str = None, progress=None) -> dict:
    """Spherize a surface PLY mesh.

    Steps:
      1. Euler characteristic check (must be 2)
      2. matchmaker/meshparam.py → initial sphere parameterisation (port of the old meshparam binary)
      3. matchmaker/meshgeometry.py → Laplace-smoothed normalised sphere
      4. homogeneous.py → uniform vertex density

    If ``out_dir`` is given, writes ``sphere.ply`` there; otherwise writes
    ``<stem>.sphere.ply`` alongside the input (legacy behaviour).
    Returns ``{"sphere_path": str, "euler": int}``.
    """
    input_path = str(input_path)
    if not input_path.endswith(".ply"):
        raise ValueError("Input must be a .ply file")

    dir_ = os.path.dirname(input_path)
    base = os.path.splitext(os.path.basename(input_path))[0]

    if out_dir is not None:
        os.makedirs(str(out_dir), exist_ok=True)
        sphere_path = os.path.join(str(out_dir), "sphere.ply")
    else:
        sphere_path = input_path[:-4] + ".sphere.ply"

    tmp2 = os.path.join(dir_, f".{base}.mm_tmp2.ply")

    homogeneous  = _find_tool("homogeneous.py")

    def _emit(p):
        if progress:
            progress(p)

    # ── Step 1: Euler characteristic ─────────────────────────────────────────
    _emit(0.05)
    v, f = igl.read_triangle_mesh(input_path)
    euler = euler_characteristic(f)
    if euler != 2:
        raise ValueError(
            f"Euler characteristic = {euler} (expected 2). "
            "Mesh must have sphere topology."
        )
    _emit(0.10)

    try:
        # ── Step 2: spherical parametrisation (matchmaker/meshparam.py) ──────
        sphere = spherical_parametrisation(v, f)
        _emit(0.40)

        # ── Step 3: normalise + Laplace smoothing that keeps radii (matchmaker/meshgeometry.py)
        igl.write_triangle_mesh(tmp2, smooth_sphere(sphere, f).astype(np.float32), f)
        _emit(0.70)

        # ── Step 4: homogeneous.py (Quadrants CPU) ──────────────────────────────
        r = sp.run(
            [sys.executable, homogeneous,
             "-i", tmp2,
             "-o", sphere_path,
             "-n", str(_SPHERIZE_N),
             "-s", str(_SPHERIZE_S),
             "-t", str(_SPHERIZE_T),
             "-a", str(_SPHERIZE_A)],
            capture_output=True,
        )
        if r.returncode != 0:
            stderr = r.stderr.decode(errors="replace")
            stdout = r.stdout.decode(errors="replace")
            raise RuntimeError(f"homogeneous.py failed:\n{stderr or stdout}")
        _emit(1.0)

    finally:
        for p in (tmp2,):
            try:
                os.unlink(p)
            except FileNotFoundError:
                pass

    return {"sphere_path": sphere_path, "euler": euler}


def run_morph(ref_sphere_path, sulci_ref, sulci_mov, out_dir,
              *, rot_ref_path=None, rot_mov_path=None, untangle=True, progress=None,
              method="sbn") -> dict:
    """Run SBN morph via morph_runner.mjs and save morph.sphere.ply.

    sulci_ref, sulci_mov: parsed sulci.json content (list of dicts).
    Writes morph.sphere.ply into out_dir.

    untangle: remove folded triangles from the morphed sphere (cheap; fresh morphs can have
    hundreds, moving vertices by <= ~0.075 on the unit sphere). See matchmaker/untangle.py.
    method: "sbn" (Beier–Neely, default) or "polymobius" (diffeomorphic, matchmaker/polymobius.py).
    Returns {"morph_sphere_path": str, "folds_before": int, "folds_after": int}.
    """
    if method == "polymobius":
        from .polymobius import run_morph as _run_morph_polymobius
        return _run_morph_polymobius(ref_sphere_path, sulci_ref, sulci_mov, out_dir, rot_ref_path=rot_ref_path,
                                     rot_mov_path=rot_mov_path, untangle=untangle, progress=progress)
    if method != "sbn":
        raise ValueError(f"unknown morph method: {method}")
    import json as _json
    import tempfile as _tmp
    import numpy as _np

    out_dir = str(out_dir)
    os.makedirs(out_dir, exist_ok=True)
    morph_path = os.path.join(out_dir, "morph.sphere.ply")

    def _emit(p):
        if progress:
            progress(p)

    _emit(0.05)
    V, F = _read_ply(ref_sphere_path)
    # Do NOT mean-centre V here — morph_runner.mjs normalises to the unit sphere,
    # and centring before normalisation shifts vertices to slightly different unit-sphere
    # positions than the reference (which normalises the raw vertices directly).
    _emit(0.15)

    runner = str(Path(__file__).parent / "morph_runner.mjs")

    tmp_ref = _tmp.NamedTemporaryFile(mode="w", suffix="_sulci_ref.json", delete=False)
    tmp_mov = _tmp.NamedTemporaryFile(mode="w", suffix="_sulci_mov.json", delete=False)
    try:
        _json.dump(sulci_ref, tmp_ref); tmp_ref.close()
        _json.dump(sulci_mov, tmp_mov); tmp_mov.close()

        stdin_payload = {
            "vertices":     V.tolist(),
            "faces":        F.tolist(),
            "sulci_ref_path": tmp_ref.name,
            "sulci_mov_path": tmp_mov.name,
        }
        if rot_ref_path:
            stdin_payload["rot_ref_path"] = str(rot_ref_path)
        if rot_mov_path:
            stdin_payload["rot_mov_path"] = str(rot_mov_path)

        _emit(0.20)
        r = sp.run(
            ["node", runner],
            input=_json.dumps(stdin_payload),
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            raise RuntimeError(f"morph_runner.mjs failed:\n{r.stderr or r.stdout}")
        _emit(0.85)

        out = _json.loads(r.stdout)
        morphed = _np.array(out["vertices"], dtype=_np.float32)
        folds_before = folds_after = _count_folds(morphed, F)
        if untangle and folds_before:
            morphed, info = _untangle(morphed, F)
            morphed = morphed.astype(_np.float32)
            folds_after = info["folds_after"]
        igl.write_triangle_mesh(morph_path, morphed, F)
        _emit(1.0)

    finally:
        for p in (tmp_ref.name, tmp_mov.name):
            try:
                os.unlink(p)
            except FileNotFoundError:
                pass

    return {"morph_sphere_path": morph_path,
            "folds_before": folds_before, "folds_after": folds_after}


def run_match(ref_ply, ref_sphere, ref_rot,
              mov_ply, mov_sphere, mov_rot,
              morph_sphere_path, out_dir,
              *, k=100, nsteps=1,
              w_smooth=1.0, w_deform=10.0, w_project=1.0, w_bar=DEFAULT_W_BAR,
              progress=None) -> dict:
    """Run matchmesh2 to align the moving sphere to the reference sphere.

    Creates ref/ and mov/ staging dirs under out_dir with symlinks, then
    calls matchmesh_runner.py as a subprocess. Progress pulses between
    0.15 and 0.85 as optimisation iterations arrive on stdout.

    w_bar: weight of the fold barrier (matchmaker/untangle.py) added to the energy; 0 disables
    it and gives the original matchmesh behaviour. With w_bar > 0 the matched sphere has no
    folded triangle and the matching energy is usually lower (docs/34.invertible-merge.md).

    Returns {"matched_ply", "matched_sphere", "folds": folded triangles in the matched sphere}.
    """
    out_dir = str(out_dir)

    def _emit(p):
        if progress:
            progress(p)

    # Create staging directories
    ref_dir = os.path.join(out_dir, "ref")
    mov_dir = os.path.join(out_dir, "mov")
    os.makedirs(ref_dir, exist_ok=True)
    os.makedirs(mov_dir, exist_ok=True)
    _emit(0.05)

    def _link(src, dst):
        if src and os.path.exists(str(src)):
            if os.path.lexists(dst):
                os.unlink(dst)
            os.symlink(os.path.abspath(str(src)), dst)

    _link(ref_ply,    os.path.join(ref_dir, "surf.ply"))
    _link(ref_sphere, os.path.join(ref_dir, "surf.sphere.ply"))
    if ref_rot:
        _link(ref_rot, os.path.join(ref_dir, "rotation.txt"))
    _link(mov_ply,    os.path.join(mov_dir, "surf.ply"))
    _link(mov_sphere, os.path.join(mov_dir, "surf.sphere.ply"))
    if mov_rot:
        _link(mov_rot, os.path.join(mov_dir, "rotation.txt"))
    _emit(0.10)

    runner = str(Path(__file__).parent / "matchmesh_runner.py")
    # matchmesh2 "ref" = UI's mov (brain to project onto) = mov_dir
    # matchmesh2 "mov" = UI's ref (sphere to deform)      = ref_dir
    # (see docs/20.checkpoint-16.md "Discovery 4")
    cmd = [
        sys.executable, runner,
        mov_dir, ref_dir, str(morph_sphere_path), out_dir,  # swap: mov→mm_ref, ref→mm_mov
        str(nsteps), str(k), str(w_smooth), str(w_deform), str(w_project), str(w_bar),
    ]

    proc = sp.Popen(cmd, stdout=sp.PIPE, stderr=sp.STDOUT, text=True)
    iter_count = 0
    tail = []
    for line in proc.stdout:
        print(line, end="", flush=True)
        tail.append(line)
        tail = tail[-40:]
        if "iter:" in line:
            iter_count += 1
            phase = (iter_count // 10) % 2
            _emit(0.85 if phase else 0.15)

    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(
            f"matchmesh_runner failed (exit {proc.returncode}):\n" + "".join(tail)
        )

    _emit(1.0)
    matched_ply    = os.path.join(out_dir, f"surf.{nsteps - 1}.ply")
    matched_sphere = os.path.join(out_dir, f"surf.{nsteps - 1}.sphere.ply")

    # Save UI-ref's native surface for trajectory use.
    # sphere.ply and raw mesh share the same topology (same vertex/face count),
    # so the raw mesh vertices ARE the native surface at sphere topology — no projection.
    # ref_ply is UI's ref (this function's own parameter — passed straight through by
    # both cli_match.py and the frontend; only the matchmesh_runner call above applies
    # the matchmesh2/4 naming inversion, so ref_ply/mov_ply keep their literal meaning here).
    try:
        ref_V2, ref_F2 = _read_ply(ref_ply)
        igl.write_triangle_mesh(os.path.join(out_dir, "ref_surf.ply"), ref_V2, ref_F2)
    except Exception:
        pass  # non-fatal; trajectory falls back on-the-fly

    folds = None
    try:
        Sm, Fm = _read_ply(matched_sphere)
        folds = _count_folds(Sm, Fm)
    except Exception:
        pass  # informational only

    return {"matched_ply": matched_ply, "matched_sphere": matched_sphere, "folds": folds}


def compute_curvature(mesh_path: str, *, out_dir: str = None, progress=None) -> dict:
    """Compute mean curvature and sulcal depth for a surface PLY mesh (matchmaker/meshgeometry.py).

    Pre-smooths the centred mesh (Laplace 0.5 x 5), then writes the mean curvature and the
    integrated curvature (sulcal depth, 20 diffusion steps), both normalised to [-1, 1].

    If ``out_dir`` is given, writes ``curv.txt.gz`` and ``sulc.txt.gz`` there;
    otherwise writes ``<base>.curv/sulc.txt.gz`` alongside the input (legacy).
    Returns ``{"curv_path": str, "sulc_path": str}``.
    """
    mesh_path = str(mesh_path)
    if not mesh_path.endswith(".ply"):
        raise ValueError("Input must be a .ply file")

    if out_dir is not None:
        os.makedirs(str(out_dir), exist_ok=True)
        curv_gz = os.path.join(str(out_dir), "curv.txt.gz")
        sulc_gz = os.path.join(str(out_dir), "sulc.txt.gz")
    else:
        base = mesh_path[:-4]
        curv_gz, sulc_gz = base + ".curv.txt.gz", base + ".sulc.txt.gz"

    def _emit(p):
        if progress:
            progress(p)

    _emit(0.05)
    v, f = igl.read_triangle_mesh(mesh_path)
    curv, sulc = curvature_maps(v, f)
    _emit(0.80)
    for data, dst in ((curv, curv_gz), (sulc, sulc_gz)):
        with gz.open(dst, "wt") as fh:               # "txt1" format: header "n 1 3", one value per line
            fh.write(f"{len(data)} 1 3\n")
            fh.writelines(f"{x:f}\n" for x in data)
    _emit(1.0)

    return {"curv_path": curv_gz, "sulc_path": sulc_gz}


# ── Trajectory helpers ────────────────────────────────────────────────────────

def _sphere_retopo(Sit, Sii, Ssi, Vsi, Ft, Fi):
    """Barycentric retopology: express (Vsi, Ssi) in the target topology Ft.

    Sit, Ft  — intermediate sphere in target topology
    Sii, Fi  — intermediate sphere in intermediate topology (rotation-applied annotation sphere)
    Ssi      — source sphere in intermediate topology (surf.0.sphere.ply)
    Vsi      — source native in intermediate topology (surf.0.ply)

    Returns (Vst, Sst, Ft).
    """
    _, I, C, _ = igl.signed_distance(
        Sit.astype(np.float64), Sii.astype(np.float64), Fi
    )
    F_idx = Fi[I, :]
    Va = Sii[F_idx[:, 0]].astype(np.float64)
    Vb = Sii[F_idx[:, 1]].astype(np.float64)
    Vc = Sii[F_idx[:, 2]].astype(np.float64)
    B = igl.barycentric_coordinates(C.astype(np.float64), Va, Vb, Vc)

    def _interp(src):
        a = src[F_idx[:, 0]].astype(np.float64)
        b = src[F_idx[:, 1]].astype(np.float64)
        c = src[F_idx[:, 2]].astype(np.float64)
        return (a * B[:, 0:1] + b * B[:, 1:2] + c * B[:, 2:3]).astype(np.float32)

    return _interp(Vsi), _interp(Ssi), Ft


def _uniform_laplacian(F):
    """Uniform Laplacian: adjacency matrix minus degree matrix."""
    import scipy.sparse
    A = igl.adjacency_matrix(F)
    deg = np.array(A.sum(axis=1)).ravel()
    D = scipy.sparse.diags(deg, format="csr")
    return (A - D).astype(np.float64)


def _project_onto_surface(V_query, V_ref, F_ref):
    """Return closest point on (V_ref, F_ref) for each vertex in V_query."""
    _, _, C, _ = igl.signed_distance(
        V_query.astype(np.float64), V_ref.astype(np.float64), F_ref
    )
    return C.astype(np.float32)


def _sphere_project_onto_mesh(sphere_V, raw_V, raw_F):
    """Project unit-sphere vertices onto a native-scale mesh.

    The sphere (radius ~1, centred at origin) and the raw mesh live in different
    coordinate spaces.  This normalises the raw mesh to unit-sphere scale before
    the signed-distance query, then maps the result back to mm coordinates.

    sphere_V — (N, 3) float, unit-sphere vertices (pre-rotation annotation sphere)
    raw_V    — (M, 3) float, native mesh vertices (mm scale, any centroid)
    raw_F    — (K, 3) int,   native mesh faces

    Returns (N, 3) float32 — surface positions in the native (mm) coordinate frame.
    """
    raw_d = raw_V.astype(np.float64)
    centroid = raw_d.mean(axis=0)
    max_rad = float(np.linalg.norm(raw_d - centroid, axis=1).max())
    if max_rad < 1e-8:
        raise ValueError("Raw mesh has zero spatial extent")
    raw_norm = (raw_d - centroid) / max_rad
    _, _, C_norm, _ = igl.signed_distance(
        sphere_V.astype(np.float64), raw_norm, raw_F
    )
    return (C_norm * max_rad + centroid).astype(np.float32)


def _icp(V_ref, F_ref, V_mov, maxiter=100, tol=1e-6):
    """Rigid ICP: align V_mov toward the surface (V_ref, F_ref)."""
    V = V_mov.astype(np.float64).copy()
    Vr = V_ref.astype(np.float64)
    dist0 = -1.0
    for _ in range(maxiter):
        _, _, C, _ = igl.signed_distance(V, Vr, F_ref)
        omov = V.mean(axis=0)
        oout = C.mean(axis=0)
        cov = (V - omov).T @ (C - oout)
        U, _, Vt = np.linalg.svd(cov)
        R = U @ Vt
        t = omov - oout @ R
        V = V @ R - t
        dist = float(np.arccos(np.clip((np.trace(R) - 1) / 2, -1.0, 1.0)))
        dist += float(np.sum(t ** 2))
        diff = dist if dist0 < 0 else abs(dist - dist0)
        if diff < tol:
            break
        dist0 = dist
    return V.astype(np.float32)


def _invert_pair(rot_spheres, ref_id, mov_id, matches, project_root=None):
    """Compute mov_id's surface in ref_id's topology by inverting match {ref_id}_as_{mov_id}.

    In that match, ref_id played the mov role and mov_id played the ref role, so:
      surf.0.sphere.ply = ref_id's optimised sphere in mov_id's face topology
      ref_surf.ply      = mov_id's native surface in mov_id's sphere topology

    If ref_surf.ply is absent, or present but stale (wrong vertex count — e.g. written
    before a fix to which subject it holds), falls back to projecting mov_id's raw mesh
    onto its annotation sphere — requires project_root to be set.

    Returns (V, S, F): mov_id's surface and sphere expressed in ref_id's face topology.
    """
    inv_dir = matches / f"{ref_id}_as_{mov_id}"
    Sii, Fi = _read_ply(str(inv_dir / "surf.0.sphere.ply"))  # ref_id's sphere in mov_id topology
    Sit, Ft = rot_spheres[ref_id]                             # ref_id's annotation sphere (target)
    Ssi, _  = rot_spheres[mov_id]                             # mov_id's annotation sphere

    Vsi = None
    ref_surf_p = inv_dir / "ref_surf.ply"
    if ref_surf_p.exists():
        Vtmp, _ = _read_ply(str(ref_surf_p))                 # mov_id's surface in mov_id topology
        if len(Vtmp) == len(Ssi):  # sanity: must share mov_id's topology, else fall back
            Vsi = Vtmp

    if Vsi is None:
        if project_root is None:
            raise FileNotFoundError(
                f"ref_surf.ply missing or stale in {inv_dir}; re-run the match to "
                "regenerate it, or pass project_root to fall back to the raw mesh"
            )
        raw_p = Path(project_root) / "data" / "raw" / "meshes" / mov_id / "mesh.ply"
        if not raw_p.exists():
            raise FileNotFoundError(
                f"ref_surf.ply missing or stale in {inv_dir} and raw mesh not found at {raw_p}"
            )
        # sphere.ply and raw mesh share the same topology; raw mesh vertices = surface at
        # sphere topology directly — no projection needed.
        Vsi, _ = _read_ply(str(raw_p))

    return _sphere_retopo(Sit, Sii, Ssi, Vsi, Ft, Fi)


class _Untangler:
    """Post-hoc fold removal for the maps built along a trajectory chain.

    A sphere ``S`` holds, for every vertex of a target topology, a position on subject
    ``mov``'s sphere. After untangling ``S`` the matching native surface is corrected by the
    change of the subject's native-surface lookup, V += native(S_new) - native(S_old), so
    vertices that did not move keep exactly the standard result.
    """

    def __init__(self, rot_spheres, project_root, lam=100.0):
        self.rot = rot_spheres
        self.root = Path(project_root)
        self.lam = lam
        self.log = []
        self._raw = {}

    def _native(self, S, mov):
        if mov not in self._raw:
            self._raw[mov] = _read_ply(str(self.root / "data" / "raw" / "meshes" / mov / "mesh.ply"))[0]
        Sm, Fm = self.rot[mov]
        _, I, C, _ = igl.signed_distance(S.astype(np.float64), Sm.astype(np.float64), Fm)
        f = Fm[I]
        B = igl.barycentric_coordinates(C, *[Sm[f[:, k]].astype(np.float64) for k in range(3)])
        return sum(self._raw[mov][f[:, k]].astype(np.float64) * B[:, k:k + 1] for k in range(3))

    def sphere(self, S, F, tag):
        S2, info = _untangle(S, F, lam=self.lam)
        info["stage"] = tag
        self.log.append(info)
        if info["folds_before"]:
            print(f"untangle {tag}: folds {info['folds_before']} -> {info['folds_after']}", flush=True)
        return S if info["folds_before"] == 0 else S2.astype(np.float32)

    def fix(self, S, V, F, mov, tag):
        """Untangle sphere S and move the native surface V accordingly. Returns (S, V)."""
        S2 = self.sphere(S, F, tag)
        if S2 is S:
            return S, V
        V2 = V.astype(np.float64) + self._native(S2, mov) - self._native(S, mov)
        return S2, V2.astype(np.float32)

    def stage_match(self, match_dir, staging_root):
        """Copy of a match dir (symlinks) whose surf.0.sphere.ply is untangled. Returns the
        directory that now plays the role of ``matches_dir`` for that one match."""
        sd = Path(staging_root) / Path(match_dir).name
        sd.mkdir(parents=True, exist_ok=True)
        for f in Path(match_dir).iterdir():
            if f.name != "surf.0.sphere.ply" and not (sd / f.name).exists():
                (sd / f.name).symlink_to(f.resolve())
        S, F = _read_ply(str(Path(match_dir) / "surf.0.sphere.ply"))
        igl.write_triangle_mesh(str(sd / "surf.0.sphere.ply"), self.sphere(S, F, f"A {sd.name}"), F)
        return Path(staging_root)


# ── run_trajectory phases ─────────────────────────────────────────────────────

def _load_rotated_spheres(seq, anns_dir, dest_dir):
    """Load each subject's annotation sphere, apply its rotation.txt, and write
    {sid}.sphere.ply into dest_dir. Returns {sid: (rotated_V float32, F int32)}."""
    rot_spheres = {}
    for sid in seq:
        sph_v, sph_f = _read_ply(str(anns_dir / sid / "sphere.ply"))
        rot_txt = (anns_dir / sid / "rotation.txt").read_text()
        rows = [r.split() for r in rot_txt.strip().splitlines() if r.strip()]
        rot = np.array([[float(v) for v in r] for r in rows])
        with np.errstate(divide='ignore', over='ignore', invalid='ignore'):
            rotated = (sph_v.astype(np.float64) @ rot[:3, :3]).astype(np.float32)
        rot_spheres[sid] = (rotated, sph_f)
        igl.write_triangle_mesh(str(dest_dir / f"{sid}.sphere.ply"), rotated, sph_f)
    return rot_spheres


def _smooth_pairwise_deformations(seq, matches_dir, dest_dir, rot_spheres, project_root,
                                   mode, n_deformation_smooth, _emit=None, untangler=None,
                                   staging_dir=None):
    """For each adjacent (ref, mov) pair in seq, get mov's matched surface/sphere in ref
    topology (inverting the match if only the reverse direction was computed), optionally
    smoothing the deformation field toward the ref surface. Writes {mov}_as_{ref}.ply/
    .sphere.ply into dest_dir. Returns (pair_plys, pair_sphere_plys), each keyed by
    (mov, ref) -> path str."""
    import shutil as _shutil

    pair_plys        = {}  # {(mov, ref): path to matched native in ref topology}
    pair_sphere_plys = {}  # {(mov, ref): path to matched sphere in ref topology}
    n_pairs = len(seq) - 1
    for k, (ref, mov) in enumerate(zip(seq, seq[1:])):
        fwd_dir = matches_dir / f"{mov}_as_{ref}"
        inv_dir = matches_dir / f"{ref}_as_{mov}"
        use_inverse = not (fwd_dir / "surf.0.ply").exists() and (inv_dir / "surf.0.ply").exists()

        dst_ply = str(dest_dir / f"{mov}_as_{ref}.ply")
        sph_ply = str(dest_dir / f"{mov}_as_{ref}.sphere.ply")

        if use_inverse:
            inv_matches = matches_dir
            if untangler:  # stage A: untangle the stored match before inverting it
                inv_matches = untangler.stage_match(inv_dir, staging_dir)
            V_inv, S_inv, F_inv = _invert_pair(rot_spheres, ref, mov, inv_matches,
                                                project_root=project_root)
            if untangler:  # stage B: inversion can create folds of its own
                S_inv, V_inv = untangler.fix(S_inv, V_inv, F_inv, mov, f"B {mov}_as_{ref}")
            igl.write_triangle_mesh(dst_ply, V_inv, F_inv)
            igl.write_triangle_mesh(sph_ply, S_inv, F_inv)
            pair_plys[(mov, ref)]        = dst_ply
            pair_sphere_plys[(mov, ref)] = sph_ply
        else:
            m_dir   = fwd_dir
            src_ply = str(m_dir / "surf.0.ply")

            if mode == "smooth" and n_deformation_smooth > 0:
                # Va = ref native surface in sphere topology (= raw mesh, same topology).
                # ref_surf.ply (written by run_match) is canonical; fall back to raw mesh.
                ref_surf_p = m_dir / "ref_surf.ply"
                _, surf_F = _read_ply(src_ply)
                if ref_surf_p.exists():
                    Va_tmp, _ = _read_ply(str(ref_surf_p))
                    if len(Va_tmp) == len(surf_F):  # sanity: same topology
                        Va, F = Va_tmp, surf_F
                    else:
                        Va = None
                else:
                    Va = None
                if Va is None:
                    raw_p = Path(project_root) / "data" / "raw" / "meshes" / ref / "mesh.ply"
                    if raw_p.exists():
                        Va, F = _read_ply(str(raw_p))  # same topology as sphere.ply
                    else:
                        Va, F = _read_ply(src_ply)  # last resort

                Vb, _ = _read_ply(src_ply)
                L = _uniform_laplacian(F)
                vres = Vb.astype(np.float64)
                Va_d = Va.astype(np.float64)
                Vref_d = Va_d.copy()
                for _ in range(n_deformation_smooth):
                    delta = Va_d - vres
                    smooth_d = delta + L @ delta  # one uniform Laplacian step
                    vtmp = (Va_d - smooth_d).astype(np.float32)
                    vres = _project_onto_surface(vtmp, Vref_d.astype(np.float32), F).astype(np.float64)
                igl.write_triangle_mesh(dst_ply, vres.astype(np.float32), F)
            else:
                _shutil.copy2(src_ply, dst_ply)

            pair_plys[(mov, ref)]        = dst_ply
            pair_sphere_plys[(mov, ref)] = str(m_dir / "surf.0.sphere.ply")
            if untangler:  # stage B (forward match)
                S_f, F_f = _read_ply(pair_sphere_plys[(mov, ref)])
                V_f, _   = _read_ply(dst_ply)
                S_f, V_f = untangler.fix(S_f, V_f, F_f, mov, f"B {mov}_as_{ref}")
                igl.write_triangle_mesh(dst_ply, V_f, F_f)
                igl.write_triangle_mesh(sph_ply, S_f, F_f)
                pair_sphere_plys[(mov, ref)] = sph_ply

        if _emit:
            _emit(0.10 + 0.30 * (k + 1) / n_pairs)

    return pair_plys, pair_sphere_plys


def _retopologize_chain(seq, dest_dir, rot_spheres, pair_plys, pair_sphere_plys, _emit=None,
                        untangler=None):
    """Chain barycentric retopology maps so every subject in seq[1:] is expressed in
    seq[0]'s face topology. Writes {mov}_as_{seq[0]}.ply/.sphere.ply into dest_dir.
    Returns (ref_F, retopo) where retopo = {sid: V native-surface array}."""
    V0, ref_F = _read_ply(pair_plys[(seq[1], seq[0])])        # seq[0] face topology
    S0, _     = _read_ply(pair_sphere_plys[(seq[1], seq[0])])  # sphere in seq[0] topology

    igl.write_triangle_mesh(str(dest_dir / f"{seq[1]}_as_{seq[0]}.ply"),    V0,  ref_F)
    igl.write_triangle_mesh(str(dest_dir / f"{seq[1]}_as_{seq[0]}.sphere.ply"), S0, ref_F)
    retopo = {seq[1]: V0}

    n_pairs = len(seq) - 1
    for k, (ref, mov) in enumerate(zip(seq[1:], seq[2:]), start=1):
        Sit, Ft = _read_ply(str(dest_dir / f"{ref}_as_{seq[0]}.sphere.ply"))
        Sii, Fi = rot_spheres[ref]
        Ssi, _  = _read_ply(pair_sphere_plys[(mov, ref)])
        Vsi, _  = _read_ply(pair_plys[(mov, ref)])
        V, S, Ft = _sphere_retopo(Sit, Sii, Ssi, Vsi, Ft, Fi)
        if untangler:  # stage C: composition along the chain creates most folds
            S, V = untangler.fix(S, V, Ft, mov, f"C {mov}_as_{seq[0]}")
        igl.write_triangle_mesh(str(dest_dir / f"{mov}_as_{seq[0]}.ply"),         V, Ft)
        igl.write_triangle_mesh(str(dest_dir / f"{mov}_as_{seq[0]}.sphere.ply"), S, Ft)
        retopo[mov] = V
        if _emit:
            _emit(0.40 + 0.30 * k / n_pairs)

    return ref_F, retopo


def _build_frame_list(seq, matches_dir, project_root, rot_spheres, retopo):
    """Assemble the ordered list of native-surface arrays for playback, youngest→oldest:
    seq[1:] reversed (already retopologized to seq[0]'s topology in `retopo`) followed by
    seq[0]'s own native surface (found via ref_surf.ply from the first pairwise match,
    falling back to the raw mesh, falling back to retopo[seq[1]] as a last resort).
    Returns list[np.ndarray]."""
    # sphere.ply and raw mesh share the same topology (meshparam runs on the raw mesh),
    # so raw_mesh[i] IS the surface position for sphere vertex i — no projection needed.
    # ref_surf.ply (written by run_match since the fix) is equivalent; use it when the
    # vertex count matches, otherwise fall back to the raw mesh directly.
    first_m = matches_dir / f"{seq[1]}_as_{seq[0]}"
    ref_surf_p = first_m / "ref_surf.ply"
    V_ref_native = None
    if ref_surf_p.exists():
        Vtmp, _ = _read_ply(str(ref_surf_p))
        if len(Vtmp) == len(rot_spheres[seq[0]][0]):
            V_ref_native = Vtmp  # correct topology
    if V_ref_native is None:
        raw_p = Path(project_root) / "data" / "raw" / "meshes" / seq[0] / "mesh.ply"
        if raw_p.exists():
            V_ref_native, _ = _read_ply(str(raw_p))
        else:
            V_ref_native = retopo[seq[1]].copy()  # last resort: duplicate first retopo frame

    V_frames = [retopo[mov] for mov in reversed(seq[1:])]  # youngest first
    V_frames.append(V_ref_native)                           # oldest last
    return V_frames


def _smooth_trajectory_frames(V_frames, ref_F, mode, do_icp,
                               n_trajectory_smooth, n_spatial_smooth, lambda_spatial):
    """If mode == 'smooth', interpolate midpoints between keyframes (optionally ICP-aligned)
    and apply temporal + spatial smoothing across the sequence. Returns V_frames unchanged
    (same list, same length) if mode != 'smooth' or no smoothing was requested."""
    if not (mode == "smooth" and (n_trajectory_smooth > 0 or do_icp)):
        return V_frames

    nf = len(V_frames)
    ns = nf * 2 - 1
    V_all = [None] * ns
    for i, V in enumerate(V_frames):
        V_all[i * 2] = V.astype(np.float64)

    if do_icp:
        for i in range(0, ns - 1, 2):
            V_all[i + 2] = _icp(
                V_all[i].astype(np.float32), ref_F,
                V_all[i + 2].astype(np.float32),
            ).astype(np.float64)

    # Insert midpoint interpolants
    for i in range(0, ns - 1, 2):
        V_all[i + 1] = (V_all[i] + V_all[i + 2]) / 2

    # Pull keyframes toward their neighbours
    for i in range(2, ns - 1, 2):
        V_all[i] = V_all[i - 1] / 8 + V_all[i] * (3 / 4) + V_all[i + 1] / 8

    # Temporal + spatial smoothing
    for _ in range(n_trajectory_smooth):
        tr = list(V_all)
        for j in range(1, ns - 1):
            tr[j] = V_all[j - 1] / 8 + V_all[j] * (3 / 4) + V_all[j + 1] / 8
        V_all = tr
        if n_spatial_smooth > 0 and lambda_spatial > 0:
            L = _uniform_laplacian(ref_F)
            for j in range(ns):
                Vj = V_all[j].copy()
                for _ in range(n_spatial_smooth):
                    Vj = Vj + lambda_spatial * (L @ Vj)
                V_all[j] = Vj

    return [V_all[i].astype(np.float32) for i in range(0, ns, 2)]


def _write_trajectory_output(dest_dir, V_frames, ref_F, params):
    """Center each frame (recording its translation), write playback frames to
    {dest_dir}/trajectory/{i*2}.ply, and write params.json (adding created/n_frames/
    translations to the given params dict). Returns {"trajectory_dir": str, "n_frames": int}."""
    import json as _json
    from datetime import datetime as _dt, timezone as _tz

    translations = []
    centered_frames = []
    for V in V_frames:
        c = V.mean(axis=0)
        translations.append(c.tolist())
        centered_frames.append((V - c).astype(np.float32))

    traj_dir = dest_dir / "trajectory"
    traj_dir.mkdir(exist_ok=True)
    for i, V in enumerate(centered_frames):
        igl.write_triangle_mesh(str(traj_dir / f"{i * 2}.ply"), V, ref_F)

    params = dict(params)
    params["created"]      = _dt.now(_tz.utc).isoformat()
    params["n_frames"]     = len(centered_frames)
    params["translations"] = translations
    (dest_dir / "params.json").write_text(_json.dumps(params, indent=2))

    return {"trajectory_dir": str(dest_dir), "n_frames": len(centered_frames)}


def _joint_frames(seq, root, dest, rot_spheres, ref_F, K, w_bar, progress=None):
    """Joint fold-free optimisation starting from the (untangled) chain spheres already written
    in ``dest``. Overwrites {sid}_as_{seq[0]}.sphere.ply/.ply with the optimised results.
    Returns (V_frames youngest->oldest, energy terms)."""
    from .trajectory_joint import optimise_joint

    raw = {sid: _read_ply(str(root / "data" / "raw" / "meshes" / sid / "mesh.ply"))[0] for sid in seq}
    for sid in seq:
        if len(raw[sid]) != len(rot_spheres[sid][0]):
            raise ValueError(f"{sid}: raw mesh and sphere have different vertex counts")
    start = []
    for sid in seq[1:]:
        S, _ = _read_ply(str(dest / f"{sid}_as_{seq[0]}.sphere.ply"))
        S = S.astype(np.float64)
        start.append(S / np.linalg.norm(S, axis=1)[:, None])

    sph, frames, terms = optimise_joint(
        [rot_spheres[s][0] for s in seq], [rot_spheres[s][1] for s in seq],
        [raw[s] for s in seq], raw[seq[0]].astype(np.float64),
        K=K, w_bar=w_bar, start=start, progress=progress,
    )
    for sid, S, V in zip(seq[1:], sph, frames[1:]):
        igl.write_triangle_mesh(str(dest / f"{sid}_as_{seq[0]}.sphere.ply"), S.astype(np.float32), ref_F)
        igl.write_triangle_mesh(str(dest / f"{sid}_as_{seq[0]}.ply"), V.astype(np.float32), ref_F)
    V_frames = [V.astype(np.float32) for V in reversed(frames[1:])] + [frames[0].astype(np.float32)]
    return V_frames, terms


# ── run_trajectory ────────────────────────────────────────────────────────────

def run_trajectory(
    project_root, seq, out_dir, *,
    mode="raw",
    n_deformation_smooth=5,
    do_icp=False,
    n_trajectory_smooth=1,
    n_spatial_smooth=1,
    lambda_spatial=0.005,
    untangle=True,
    joint_K=300,
    joint_w_bar=0.01,
    progress=None,
) -> dict:
    """Build a developmental trajectory from a sequence of matched subjects.

    seq        — ordered list of subject IDs, oldest first (seq[0] is the reference topology).
    out_dir    — destination directory; created if absent.
    mode       — 'raw' (no smoothing), 'smooth' (deformation + temporal + spatial smoothing)
                 or 'joint' (fold-free joint optimisation of all frames, see trajectory_joint.py).
    untangle   — remove folded triangles from every map of the chain (inversion, composition);
                 also the starting point of mode 'joint'. Forced on for 'joint'.
    joint_K, joint_w_bar — eigenvector count and barrier weight of the joint optimisation.

    Outputs:
      {out_dir}/{sid}.sphere.ply              — rotation-applied annotation spheres
      {out_dir}/{mov}_as_{ref}.ply            — pairwise matched surface (smoothed in smooth mode)
      {out_dir}/{mov}_as_{seq[0]}.ply         — retopologized to seq[0] topology
      {out_dir}/{mov}_as_{seq[0]}.sphere.ply  — retopologized sphere
      {out_dir}/trajectory/{0,2,4,...}.ply    — final playback frames (youngest → oldest)
      {out_dir}/params.json                   — all parameters + timestamps

    Returns {"trajectory_dir": str, "n_frames": int}.
    """
    root    = Path(project_root)
    anns    = root / "data" / "derived" / "annotations"
    matches = root / "data" / "derived" / "matches"
    dest    = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)

    def _emit(p):
        if progress:
            progress(p)

    # rough progress milestones: spheres (10%), deform (40%), retopo (70%), frames (90%), done (100%)
    import shutil as _shutil
    import tempfile as _tempfile

    joint = mode == "joint"
    untangle = untangle or joint
    chain_mode = "raw" if joint else mode
    rot_spheres = _load_rotated_spheres(seq, anns, dest)
    _emit(0.10)

    untangler = _Untangler(rot_spheres, root) if untangle else None
    staging = _tempfile.mkdtemp(prefix="mm_staged_matches_") if untangle else None
    try:
        pair_plys, pair_sphere_plys = _smooth_pairwise_deformations(
            seq, matches, dest, rot_spheres, str(root), chain_mode, n_deformation_smooth,
            _emit=_emit, untangler=untangler, staging_dir=staging,
        )

        ref_F, retopo = _retopologize_chain(
            seq, dest, rot_spheres, pair_plys, pair_sphere_plys, _emit=_emit,
            untangler=untangler,
        )
    finally:
        if staging:
            _shutil.rmtree(staging, ignore_errors=True)

    V_frames = _build_frame_list(seq, matches, str(root), rot_spheres, retopo)
    joint_terms = None
    if joint:
        V_frames, joint_terms = _joint_frames(
            seq, root, dest, rot_spheres, ref_F, joint_K, joint_w_bar,
            progress=lambda p: _emit(0.40 + 0.50 * p),
        )
    else:
        V_frames = _smooth_trajectory_frames(
            V_frames, ref_F, mode, do_icp, n_trajectory_smooth, n_spatial_smooth, lambda_spatial,
        )
    _emit(0.90)

    params = {
        "seq": list(seq),
        "mode": mode,
        "n_deformation_smooth": n_deformation_smooth,
        "do_icp": do_icp,
        "n_trajectory_smooth": n_trajectory_smooth,
        "n_spatial_smooth": n_spatial_smooth,
        "lambda_spatial": lambda_spatial,
        "untangle": untangle,
        "folds_per_frame": [_count_folds(_read_ply(str(dest / f"{sid}_as_{seq[0]}.sphere.ply"))[0], ref_F)
                            for sid in seq[1:]],
    }
    if untangler is not None:
        params["untangle_log"] = untangler.log
    if joint:
        params.update({"joint_K": joint_K, "joint_w_bar": joint_w_bar, "joint_terms": joint_terms})
    result = _write_trajectory_output(dest, V_frames, ref_F, params)
    _emit(1.0)

    return result
