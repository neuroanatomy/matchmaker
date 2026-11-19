#!/usr/bin/env python3
"""
matchmaker-trajectory — Build a developmental trajectory from a sequence of matched subjects.

Usage:
    matchmaker-trajectory PROJECT_ROOT SUBJECT [SUBJECT ...] [options]

SUBJECTs are subject IDs in a Match Maker project, ordered oldest first (the first one owns the
topology of every output frame). A match must already exist for every adjacent pair, in either
direction, in <project>/data/derived/matches/ ({mov}_as_{ref}); create them with the app or with
``matchmaker-match``.

Options:
    --out-dir DIR        Output directory (default: <project>/data/derived/trajectories/<name>)
    --mode MODE          raw (default) | smooth | joint
    --no-untangle        Do not remove folded triangles from the chain (original behaviour)
    --joint-k INT        Laplacian eigenvectors per frame in joint mode (default: 300)
    --joint-w-bar F      Fold-barrier weight in joint mode (default: 0.01)
    --n-deformation-smooth, --n-trajectory-smooth, --n-spatial-smooth, --lambda-spatial, --icp
                         Smoothing options (mode smooth only)

Writes <out-dir>/trajectory/{0,2,4,...}.ply (youngest -> oldest) and params.json, which records
the options and the number of folded triangles per frame.
"""
import argparse
import sys
from pathlib import Path

from matchmaker import pipeline


def _traj_name(seq, mode):
    suffix = {"smooth": "_smooth", "joint": "_joint"}.get(mode, "")
    return "-".join(seq) + suffix


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project_root", type=Path)
    ap.add_argument("subjects", nargs="+", help="subject IDs, oldest first (at least two)")
    ap.add_argument("--out-dir", type=Path, default=None)
    ap.add_argument("--mode", choices=("raw", "smooth", "joint"), default="raw")
    ap.add_argument("--no-untangle", action="store_true")
    ap.add_argument("--joint-k", type=int, default=300)
    ap.add_argument("--joint-w-bar", type=float, default=0.01)
    ap.add_argument("--n-deformation-smooth", type=int, default=5)
    ap.add_argument("--n-trajectory-smooth", type=int, default=1)
    ap.add_argument("--n-spatial-smooth", type=int, default=1)
    ap.add_argument("--lambda-spatial", type=float, default=0.005)
    ap.add_argument("--icp", action="store_true")
    args = ap.parse_args(argv)

    root, seq = args.project_root.resolve(), args.subjects
    if len(seq) < 2:
        ap.error("need at least two subjects")
    matches = root / "data" / "derived" / "matches"
    missing = [f"{m}_as_{r}" for r, m in zip(seq, seq[1:])
               if not (matches / f"{m}_as_{r}" / "surf.0.ply").exists()
               and not (matches / f"{r}_as_{m}" / "surf.0.ply").exists()]
    if missing:
        sys.exit("No match found (either direction) for: " + ", ".join(missing)
                 + f"\nLooked in {matches}. Create them with the app or matchmaker-match.")

    out_dir = args.out_dir or root / "data" / "derived" / "trajectories" / _traj_name(seq, args.mode)
    result = pipeline.run_trajectory(
        root, seq, out_dir,
        mode=args.mode,
        n_deformation_smooth=args.n_deformation_smooth,
        do_icp=args.icp,
        n_trajectory_smooth=args.n_trajectory_smooth,
        n_spatial_smooth=args.n_spatial_smooth,
        lambda_spatial=args.lambda_spatial,
        untangle=not args.no_untangle,
        joint_K=args.joint_k,
        joint_w_bar=args.joint_w_bar,
    )
    print(f"\nDone. {result['n_frames']} frames in {result['trajectory_dir']}")


if __name__ == "__main__":
    main()
