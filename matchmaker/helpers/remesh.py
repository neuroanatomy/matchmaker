"""Resample a (native surface, sphere) pair to a target vertex count, keeping matching topology.

The SPHERE is remeshed with ``vorpalite`` (remesh:nb_pts, no extra smoothing), projected back to the
unit sphere, and the NATIVE surface is rebuilt by barycentric interpolation of the original native
surface at the points where the new sphere vertices fall on the original sphere. Native and sphere
therefore share vertex indices and faces, and the native surface lies exactly on the original
(piecewise-linear) surface.

``vorpalite`` is part of GraphiteThree and is the one optional external dependency of Match Maker.
Point to the GraphiteThree build directory (the one that contains ``bin/vorpalite`` and ``lib/``)
with ``--vorpalite DIR`` or the ``VORPALITE_DIR`` environment variable.

    matchmaker-remesh SRC_DIR OUT_DIR TARGET_NB_VERTICES [--vorpalite DIR]
      SRC_DIR  contains surf.ply.gz, surf.sphere.ply.gz, rotation.txt, sulci.json
      OUT_DIR  receives surf.ply.gz, surf.sphere.ply.gz, rotation.txt, sulci.json, remesh.json
"""
import argparse
import gzip
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import igl
import numpy as np

from matchmaker.untangle import count_folds, orientation


def _find_vorpalite(vorpalite_dir=None):
    d = vorpalite_dir or os.environ.get("VORPALITE_DIR")
    if not d:
        raise FileNotFoundError(
            "vorpalite not configured: pass --vorpalite DIR or set VORPALITE_DIR to the GraphiteThree "
            "build directory (containing bin/vorpalite and lib/)")
    d = Path(d)
    if not (d / "bin" / "vorpalite").exists():
        raise FileNotFoundError(f"vorpalite not found at {d / 'bin' / 'vorpalite'}")
    return d


def _read_gz_ply(path, tmp):
    p = Path(tmp) / "in.ply"
    with gzip.open(path, "rb") as f, open(p, "wb") as g:
        shutil.copyfileobj(f, g)
    V, F = igl.read_triangle_mesh(str(p))
    return V.astype(np.float64), F.astype(np.int64)


def _write_gz_ply_ascii(path, V, F):
    with gzip.open(path, "wt", compresslevel=6) as f:
        f.write("ply\nformat ascii 1.0\ncomment matchmaker-remesh\n"
                f"element vertex {len(V)}\nproperty float x\nproperty float y\nproperty float z\n"
                f"element face {len(F)}\nproperty list uchar int vertex_indices\nend_header\n")
        np.savetxt(f, V, fmt="%.9g")
        np.savetxt(f, np.hstack([np.full((len(F), 1), 3), F]), fmt="%d")


def remesh(src, out, target, *, vorpalite_dir=None):
    vdir = _find_vorpalite(vorpalite_dir)
    src, out = Path(src), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        V, F = _read_gz_ply(src / "surf.ply.gz", tmp)
        S, F2 = _read_gz_ply(src / "surf.sphere.ply.gz", tmp)
        if not ((F == F2).all() and len(V) == len(S)):
            raise ValueError("native and sphere must share topology")
        S = S / np.linalg.norm(S, axis=1)[:, None]
        sign = orientation(S, F)
        folds_in = count_folds(S, F, sign)

        # 1. remesh the sphere with vorpalite (plain remesh, no smoothing options)
        ins, outs = Path(tmp) / "sphere_in.ply", Path(tmp) / "sphere_out.ply"
        igl.write_triangle_mesh(str(ins), S, F)
        env = dict(os.environ, DYLD_LIBRARY_PATH=str(vdir / "lib"))
        r = subprocess.run([str(vdir / "bin" / "vorpalite"), "log:quiet=true", "sys:ascii=true",
                            f"remesh:nb_pts={target}", str(ins), str(outs)],
                           env=env, capture_output=True, text=True)
        if r.returncode != 0 or not outs.exists():
            raise RuntimeError(f"vorpalite failed:\n{r.stdout}\n{r.stderr}")
        S2, F3 = igl.read_triangle_mesh(str(outs))
        S2, F3 = S2.astype(np.float64), F3.astype(np.int64)

    # 2. back onto the unit sphere; make the winding match the original
    rad_raw = np.linalg.norm(S2, axis=1)
    S2 = S2 / rad_raw[:, None]
    if orientation(S2, F3) != sign:
        F3 = F3[:, ::-1].copy()
    folds_out = count_folds(S2, F3, sign)

    # 3. native surface at the new sphere vertices: barycentric lookup in the ORIGINAL sphere
    _, I, C = igl.point_mesh_squared_distance(S2, S, F)
    tri = F[I]
    B = igl.barycentric_coordinates(C, S[tri[:, 0]], S[tri[:, 1]], S[tri[:, 2]])
    V2 = sum(V[tri[:, k]] * B[:, k:k + 1] for k in range(3))

    _write_gz_ply_ascii(out / "surf.ply.gz", V2, F3)
    _write_gz_ply_ascii(out / "surf.sphere.ply.gz", S2, F3)
    for f in ("rotation.txt", "sulci.json"):
        shutil.copy(src / f, out / f)
    info = dict(src=str(src), target=int(target), n_in=len(V), n_out=len(V2), n_faces_out=len(F3),
                sphere_radius_before_renorm=[float(rad_raw.min()), float(rad_raw.max())],
                folds_in_sphere=folds_in, folds_out_sphere=folds_out,
                area_in=float(igl.doublearea(V, F).sum() / 2), area_out=float(igl.doublearea(V2, F3).sum() / 2),
                min_bary=float(B.min()), flipped_winding=bool(orientation(S2, F3) != sign))
    json.dump(info, open(out / "remesh.json", "w"), indent=1)
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("src_dir")
    ap.add_argument("out_dir")
    ap.add_argument("target", type=int, help="target number of vertices")
    ap.add_argument("--vorpalite", help="GraphiteThree build dir (default: $VORPALITE_DIR)")
    a = ap.parse_args(argv)
    try:
        print(json.dumps(remesh(a.src_dir, a.out_dir, a.target, vorpalite_dir=a.vorpalite), indent=1))
    except FileNotFoundError as e:
        raise SystemExit(str(e))
