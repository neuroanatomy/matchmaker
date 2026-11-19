#!/usr/bin/env python3
"""homogeneous.py — Quadrants-accelerated mesh vertex homogenization.

All kernels compile to native code. Defaults to CPU; pass --arch gpu
for Metal (Mac) or CUDA (Linux).

Usage:
    python homogeneous.py -i input.ply -o output.ply -n 5000 -s 0.3 -t 0.1 -a 25
"""

import argparse
import igl
import numpy as np
import quadrants as qd


def main():
    parser = argparse.ArgumentParser(
        description="Make vertex density in a spherical mesh more uniform."
    )
    parser.add_argument("-i", "--input", required=True, help="Input PLY file")
    parser.add_argument(
        "-o", "--output", default="output.ply", help="Output PLY file"
    )
    parser.add_argument(
        "-n", "--niter", type=int, default=5000, help="Number of iterations"
    )
    parser.add_argument(
        "-s", "--alpha", type=float, default=0.3,
        help="Displacement fraction (0-0.5)",
    )
    parser.add_argument(
        "-t", "--tau", type=float, default=0.1,
        help="Displacement smoothness (0-1)",
    )
    parser.add_argument(
        "-a", "--aspect-ratio", type=float, default=25,
        help="Max aspect ratio",
    )
    parser.add_argument(
        "--arch", choices=["gpu", "cpu"], default="cpu",
        help="Quadrants backend (default: cpu; gpu uses Metal on Mac, CUDA on Linux)",
    )
    args = parser.parse_args()

    print("input", args.input)
    print("output", args.output)
    print("niter", args.niter)
    print("alpha", args.alpha)
    print("tau", args.tau)
    print("aspectRatio", args.aspect_ratio)

    V, F = igl.read_triangle_mesh(args.input)
    nv, nt = V.shape[0], F.shape[0]

    qd.init(arch=qd.gpu if args.arch == "gpu" else qd.cpu)

    # ----- fields -----
    p = qd.Vector.field(3, dtype=qd.f32, shape=nv)
    tri = qd.Vector.field(3, dtype=qd.i32, shape=nt)
    f = qd.Vector.field(3, dtype=qd.f32, shape=nv)
    nc = qd.field(dtype=qd.f32, shape=nv)
    beta_f = qd.field(dtype=qd.f32, shape=nv)
    deg = qd.field(dtype=qd.f32, shape=nt)
    min_d = qd.field(dtype=qd.f32, shape=nt)

    p.from_numpy(V.astype(np.float32))
    tri.from_numpy(F.astype(np.int32))

    # ----- kernels -----

    @qd.kernel
    def init_step():
        for i in range(nv):
            f[i] = qd.Vector([0.0, 0.0, 0.0])
            nc[i] = 0.0
            beta_f[i] = 1e10
        for i in range(nt):
            deg[i] = 0.0

    @qd.kernel
    def compute_forces(max_ar: qd.f32):
        for i in range(nt):
            ia, ib, ic = tri[i][0], tri[i][1], tri[i][2]
            a, b, c = p[ia], p[ib], p[ic]

            ab = a - b
            bc = b - c
            ca = c - a
            d_ab = ab.norm()
            d_bc = bc.norm()
            d_ca = ca.norm()

            # area (Heron)
            s = (d_ab + d_bc + d_ca) / 2.0
            heron = s * (s - d_ab) * (s - d_bc) * (s - d_ca)
            A = qd.sqrt(qd.max(heron, 0.0))

            # aspect ratio
            denom = 8.0 * (s - d_ab) * (s - d_bc) * (s - d_ca)
            ar = d_ab * d_bc * d_ca / denom
            if ar > max_ar:
                deg[i] = ar

            # altitudes
            ha = A / d_bc
            hb = A / d_ca
            hc = A / d_ab

            # minimum triangle dimension
            min_d[i] = qd.min(d_ab, d_bc, d_ca, ha, hb, hc)

            # repulsion forces
            fa = bc.cross(ab.cross(bc)) / (d_bc * d_bc) / (ha * ha * ha)
            fb = ca.cross(bc.cross(ca)) / (d_ca * d_ca) / (hb * hb * hb)
            fc = ab.cross(ca.cross(ab)) / (d_ab * d_ab) / (hc * hc * hc)

            # scatter-add (atomic for parallel safety)
            qd.atomic_add(f[ia], fa)
            qd.atomic_add(f[ib], fb)
            qd.atomic_add(f[ic], fc)
            qd.atomic_add(nc[ia], 1.0)
            qd.atomic_add(nc[ib], 1.0)
            qd.atomic_add(nc[ic], 1.0)

    @qd.kernel
    def average_and_beta(alpha_val: qd.f32):
        # average force by vertex degree
        for i in range(nv):
            f[i] = f[i] / nc[i]

        # beta: per-vertex step-size limiter (scatter-min)
        for i in range(nt):
            if deg[i] > 0.0:
                continue
            ia, ib, ic = tri[i][0], tri[i][1], tri[i][2]
            max_f = qd.max(f[ia].norm(), f[ib].norm(), f[ic].norm())
            bv = alpha_val * min_d[i] / max_f
            qd.atomic_min(beta_f[ia], bv)
            qd.atomic_min(beta_f[ib], bv)
            qd.atomic_min(beta_f[ic], bv)

        # clamp and scale
        for i in range(nv):
            if beta_f[i] > 1.0:
                beta_f[i] = 1.0
            f[i] = f[i] * beta_f[i]

    @qd.kernel
    def prevent_flips():
        # sequential to match JS ordering: zeroing a vertex's force
        # is visible to subsequent triangle checks
        qd.loop_config(serialize=True)
        for i in range(nt):
            ia, ib, ic = tri[i][0], tri[i][1], tri[i][2]
            a, b, c = p[ia], p[ib], p[ic]
            at = (a + f[ia]).normalized()
            bt = (b + f[ib]).normalized()
            ct = (c + f[ic]).normalized()
            ab = at - bt
            bc = bt - ct

            zero_it = False

            if deg[i] > 0.0:
                ca = ct - at
                d_ab = ab.norm()
                d_bc = bc.norm()
                d_ca = ca.norm()
                ss = (d_ab + d_bc + d_ca) / 2.0
                ar = d_ab * d_bc * d_ca / (
                    8.0 * (ss - d_ab) * (ss - d_bc) * (ss - d_ca)
                )
                if ar > deg[i]:
                    zero_it = True

            if ab.cross(bc).dot(a) < 0.0:
                zero_it = True

            if zero_it:
                f[ia] = qd.Vector([0.0, 0.0, 0.0])
                f[ib] = qd.Vector([0.0, 0.0, 0.0])
                f[ic] = qd.Vector([0.0, 0.0, 0.0])

    @qd.kernel
    def apply_displacement(tau_val: qd.f32) -> qd.f32:
        tot_disp = 0.0
        for i in range(nv):
            v = (p[i] + f[i]).normalized()
            p[i] = p[i] * (1.0 - tau_val) + v * tau_val
            tot_disp += (v - p[i]).norm()
        return tot_disp

    # ----- main loop -----

    for iteration in range(args.niter):
        init_step()
        compute_forces(args.aspect_ratio)
        average_and_beta(args.alpha)
        prevent_flips()
        tot_disp = apply_displacement(args.tau)

        if iteration % 100 == 0:
            print(f"{iteration} total displacement: {tot_disp}")

    V_out = p.to_numpy().astype(np.float64)
    F_out = tri.to_numpy().astype(np.int64)
    igl.write_triangle_mesh(args.output, V_out, F_out)
    print("done")


if __name__ == "__main__":
    main()
