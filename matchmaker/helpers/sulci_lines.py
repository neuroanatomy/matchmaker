"""Convert between MatchMaker ``sulci.json`` landmarks and model-browser polylines.

    sulci_to_lines   sulci.json -> <name>.parts.json (+ a copy of the mesh)
    lines_to_sulci   <mesh>.parts.json -> sulci.json   (Bezier anchors with zero handles)

The mesh and the sphere must share topology (same faces, same vertex order), as produced by the
Spherize step. Landmarks live on the sphere as azimuthal-equidistant (AE) coordinates
``{px, py}``; polylines live on the native surface. See docs/33.sulci-to-model-browser-lines.md.

Commands:
    matchmaker-sulci-to-lines --mesh mesh.ply --sphere sphere.ply --sulci sulci.json --out-dir DIR
                              [--name NAME] [--step 0.03] [--rot rotation.txt]
    matchmaker-lines-to-sulci --mesh mesh.ply --sphere sphere.ply --lines mesh.parts.json --out sulci.json
"""
import argparse
import json
import os
import shutil
import time

import numpy as np
from scipy.spatial import cKDTree

from matchmaker.pipeline import _read_ply


def _read_pair(mesh_path, sphere_path):
    Vn, Fn = _read_ply(mesh_path)
    Vs, Fs = _read_ply(sphere_path)
    if not (Fn == Fs).all():
        raise ValueError("mesh and sphere must share topology")
    return Vn.astype(np.float64), Vs.astype(np.float64), Fn


def _vertex_faces(F):
    vf = {}
    for fi, f in enumerate(F):
        for v in f:
            vf.setdefault(int(v), []).append(fi)
    return vf


# ── sulci.json -> lines ──────────────────────────────────────────────────────

def ae2sphere(u, v):
    """Azimuthal-equidistant (u, v) -> unit vector (same as frontend/components/morph.js)."""
    b = np.hypot(u, v)
    if b < 1e-10:
        return np.array([0., 0., 1.])
    z = np.cos(b)
    f = np.sqrt(1 - z * z)
    return np.array([u * f / b, v * f / b, z])


def flatten_path0(path0, step):
    """path0 -> AE points (handles ix,iy / ox,oy are relative). Only curved Bezier segments are
    sampled; a straight segment (zero handles) contributes just its anchors."""
    pts = []
    for a, b in zip(path0, path0[1:]):
        P0 = np.array([a['px'], a['py']])
        P3 = np.array([b['px'], b['py']])
        P1 = P0 + [a['ox'], a['oy']]
        P2 = P3 + [b['ix'], b['iy']]
        if not any((a['ox'], a['oy'], b['ix'], b['iy'])):
            pts.append(P0)
            continue
        n = max(2, int(np.linalg.norm(P3 - P0) / step) + 1)
        t = np.linspace(0, 1, n, endpoint=False)[:, None]
        pts += list((1 - t) ** 3 * P0 + 3 * (1 - t) ** 2 * t * P1 + 3 * (1 - t) * t ** 2 * P2 + t ** 3 * P3)
    pts.append(np.array([path0[-1]['px'], path0[-1]['py']]))
    return pts


class SphereToMesh:
    """Maps a point on the unit sphere to the native surface by barycentric interpolation."""

    def __init__(self, Vsphere, Vnative, F):
        self.Vs = Vsphere / np.linalg.norm(Vsphere, axis=1, keepdims=True)
        self.Vn, self.F = Vnative, F
        self.tree = cKDTree(self.Vs)
        self.vf = _vertex_faces(F)

    def __call__(self, p):
        _, idx = self.tree.query(p, k=6)
        best = None
        for fi in {fi for v in idx for fi in self.vf[int(v)]}:
            a, b, c = self.Vs[self.F[fi]]
            n = np.cross(b - a, c - a)
            q = p * (np.dot(n, a) / np.dot(n, p))          # ray from origin onto the triangle plane
            uv = np.linalg.lstsq(np.array([b - a, c - a]).T, q - a, rcond=None)[0]
            w = np.array([1 - uv.sum(), uv[0], uv[1]])
            if best is None or w.min() > best[0].min():
                best = (w, fi)
        w, fi = best
        w = np.clip(w, 0, None)
        w /= w.sum()
        return w @ self.Vn[self.F[fi]]


def _stroke_hex(s):
    try:
        c = json.loads(s['path'])[1]['strokeColor']
        return '#%02x%02x%02x' % tuple(round(x * 255) for x in c)
    except Exception:
        return '#ff0000'


def sulci_to_lines(mesh, sphere, sulci, out_dir, *, name=None, step=0.03, rot=None):
    """Write ``<name>.parts.json`` (and a copy of the mesh) into ``out_dir``. Returns the lines."""
    Vn, Vs, F = _read_pair(mesh, sphere)
    R = None
    if rot:
        R = np.array(open(rot).read().split(), float).reshape(-1)[:16].reshape(4, 4)[:3, :3]
    to_mesh = SphereToMesh(Vs, Vn, F)

    lines, seen = [], set()
    for s in json.load(open(sulci)):
        if s['name'] in seen:
            raise ValueError('duplicate name ' + s['name'])
        seen.add(s['name'])
        pts = []
        for q in flatten_path0(s['path0'], step):
            p = ae2sphere(*q)
            pts.append(to_mesh(p @ R if R is not None else p))
        out = [pts[0]]
        for p in pts[1:]:
            if np.linalg.norm(p - out[-1]) > 1e-6:
                out.append(p)
        lines.append({'name': s['name'], 'color': _stroke_hex(s),
                      'vertices': [[round(float(x), 4) for x in p] for p in out]})

    base = name or os.path.splitext(os.path.basename(mesh))[0]
    os.makedirs(out_dir, exist_ok=True)
    shutil.copyfile(mesh, os.path.join(out_dir, base + '.ply'))
    with open(os.path.join(out_dir, base + '.parts.json'), 'w') as f:
        json.dump({'linesVersion': 1, 'lines': lines}, f, indent=1)
    return lines


# ── lines -> sulci.json ──────────────────────────────────────────────────────

def closest_on_tri(p, a, b, c):
    """Barycentric weights of the point of triangle abc closest to p (Ericson, Real-Time Collision Detection)."""
    ab, ac, ap = b - a, c - a, p - a
    d1, d2 = ab @ ap, ac @ ap
    if d1 <= 0 and d2 <= 0:
        return np.array([1., 0, 0])
    bp = p - b
    d3, d4 = ab @ bp, ac @ bp
    if d3 >= 0 and d4 <= d3:
        return np.array([0, 1., 0])
    vc = d1 * d4 - d3 * d2
    if vc <= 0 and d1 >= 0 and d3 <= 0:
        v = d1 / (d1 - d3)
        return np.array([1 - v, v, 0])
    cp = p - c
    d5, d6 = ab @ cp, ac @ cp
    if d6 >= 0 and d5 <= d6:
        return np.array([0, 0, 1.])
    vb = d5 * d2 - d1 * d6
    if vb <= 0 and d2 >= 0 and d6 <= 0:
        w = d2 / (d2 - d6)
        return np.array([1 - w, 0, w])
    va = d3 * d6 - d5 * d4
    if va <= 0 and (d4 - d3) >= 0 and (d5 - d6) >= 0:
        w = (d4 - d3) / ((d4 - d3) + (d5 - d6))
        return np.array([0, 1 - w, w])
    den = 1 / (va + vb + vc)
    v, w = vb * den, vc * den
    return np.array([1 - v - w, v, w])


def _to_sphere(p, Vn, Vs, F, tree, vf):
    _, idx = tree.query(p, k=6)
    best = None
    for fi in {fi for v in idx for fi in vf[int(v)]}:
        a, b, c = Vn[F[fi]]
        w = closest_on_tri(p, a, b, c)
        d = np.linalg.norm(w @ np.array([a, b, c]) - p)
        if best is None or d < best[0]:
            best = (d, fi, w)
    _, fi, w = best
    s = w @ Vs[F[fi]]
    return s / np.linalg.norm(s)


def sphere2ae(p):
    phi = np.arctan2(p[1], p[0])
    b = np.arccos(np.clip(p[2], -1, 1))
    return b * np.cos(phi), b * np.sin(phi)


def _hex_to_rgb(h):
    return [round(int(h[i:i + 2], 16) / 255, 5) for i in (1, 3, 5)]


def lines_to_sulci(mesh, sphere, lines, out):
    """Each polyline vertex is projected to the closest point on the native surface, carried to the
    sphere with the same barycentric weights, converted to AE coordinates and stored as a Bezier
    anchor with zero handles (straight AE segments). Writes ``out`` and returns the sulci list."""
    Vn, Vs, F = _read_pair(mesh, sphere)
    Vs = Vs / np.linalg.norm(Vs, axis=1, keepdims=True)
    tree, vf = cKDTree(Vn), _vertex_faces(F)
    t0 = int(time.time() * 1000)
    sulci = []
    for i, line in enumerate(json.load(open(lines))['lines']):
        path0, segs = [], []
        for v in line['vertices']:
            s = _to_sphere(np.array(v, float), Vn, Vs, F, tree, vf)
            if s[2] < -0.9:
                print(f"warning: {line['name']} passes near the south pole (AE distortion)")
            x, y = sphere2ae(s)
            path0.append(dict(px=x, py=y, ix=0, iy=0, ox=0, oy=0))
            segs.append([[0, 0], [0, 0], [0, 0]])   # screen coords are rebuilt from path0 on load
        path = json.dumps(["Path", {"applyMatrix": True, "opacity": 0.01, "segments": segs,
                                    "strokeColor": _hex_to_rgb(line['color']), "strokeWidth": 2}],
                          separators=(',', ':'))
        sulci.append(dict(uid=t0 + i, name=line['name'], path=path, path0=path0))
    json.dump(sulci, open(out, 'w'), indent=1)
    return sulci


# ── command-line entry points ────────────────────────────────────────────────

def main_sulci_to_lines(argv=None):
    ap = argparse.ArgumentParser(description="sulci.json -> model-browser polylines (<name>.parts.json)")
    ap.add_argument('--mesh', required=True)
    ap.add_argument('--sphere', required=True)
    ap.add_argument('--sulci', required=True)
    ap.add_argument('--out-dir', required=True)
    ap.add_argument('--name', help='output base name (default: mesh basename)')
    ap.add_argument('--step', type=float, default=0.03, help='sampling step for curved Bezier segments, AE radians')
    ap.add_argument('--rot', help='rotation.txt, only if path0 is in the rotated frame (v @ R)')
    a = ap.parse_args(argv)
    lines = sulci_to_lines(a.mesh, a.sphere, a.sulci, a.out_dir, name=a.name, step=a.step, rot=a.rot)
    print({l['name']: len(l['vertices']) for l in lines})


def main_lines_to_sulci(argv=None):
    ap = argparse.ArgumentParser(description="model-browser polylines -> sulci.json")
    for k in ('mesh', 'sphere', 'lines', 'out'):
        ap.add_argument('--' + k, required=True)
    a = ap.parse_args(argv)
    sulci = lines_to_sulci(a.mesh, a.sphere, a.lines, a.out)
    print({s['name']: len(s['path0']) for s in sulci})
