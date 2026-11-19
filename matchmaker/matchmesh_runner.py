"""
Thin wrapper around matchmaker/matchmesh.py (formerly matchmesh4.py).
Patches module-level globals (k, energy weights) before calling main().
Called as a subprocess by pipeline.run_match().

matchmesh.py minimises with the closed-form analytic gradient (energy_grad)
instead of matchmesh2.py's finite-difference approximation — see
matchmesh/docs/4.benchmark.md. matchmesh2's default finite-difference run
burns its evaluation budget on gradient estimation and typically exits via
"TOTAL NO. OF F,G EVALUATIONS EXCEEDS LIMIT" without converging; matchmesh
reliably reaches warnflag=0 in far fewer, far cheaper iterations.

Optional 10th argument w_bar > 0 adds the fold barrier of matchmaker/untangle.py to the energy
(see docs/34.invertible-merge.md): the optimiser then cannot create folded triangles and can
start from a tangled morph. The barrier is minimised with epsilon continuation (0.1 -> 0.003).

Usage:
  python matchmesh_runner.py path_ref path_mov path_morph out_dir nsteps k w_smooth w_deform w_project [w_bar]
"""
import sys
import os
import importlib.util

# Make `import matchmaker` work when this file is launched as a script from a plain checkout.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load_matchmesh():
    here = os.path.dirname(os.path.abspath(__file__))
    candidate = os.path.normpath(os.path.join(here, "matchmesh.py"))
    if not os.path.exists(candidate):
        raise FileNotFoundError(f"matchmesh.py not found at {candidate}")
    spec = importlib.util.spec_from_file_location("matchmesh", candidate)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    args = sys.argv[1:]
    if len(args) not in (9, 10):
        print(
            "Usage: matchmesh_runner.py "
            "path_ref path_mov path_morph out_dir nsteps k w_smooth w_deform w_project [w_bar]",
            file=sys.stderr,
        )
        sys.exit(1)

    path_ref, path_mov, path_morph, out_dir = args[0], args[1], args[2], args[3]
    nsteps    = int(args[4])
    k         = int(args[5])
    w_smooth  = float(args[6])
    w_deform  = float(args[7])
    w_project = float(args[8])
    w_bar     = float(args[9]) if len(args) == 10 else 0.0

    mm = _load_matchmesh()

    # Patch number of eigenvectors
    mm.k = k

    # Replace energy()/energy_grad() to use caller-supplied weights.
    # minimisation() calls energy_grad() (analytic gradient); energy() is kept
    # in sync too since check_energy_grad() and any direct callers use it.
    _ws, _wd, _wp = w_smooth, w_deform, w_project
    barrier = [None]   # built lazily: needs the mesh that load_data() puts in mm.Smov / mm.Fmov

    def patched_energy(coords):
        sph       = mm.sphere(coords)
        E_smooth  = mm.smooth_energy(sph)
        E_def     = mm.deformation_smooth_energy(sph)
        E_project = mm.project_energy(sph)
        return _ws * E_smooth + _wd * E_def + _wp * E_project

    def patched_energy_grad(coords):
        sph, pre, nrm = mm.sphere_fwd(coords, alpha=1)
        E_smooth, g_smooth = mm.smooth_energy_grad(sph)
        E_def, g_def       = mm.deformation_smooth_energy_grad(sph)
        E_project, g_project = mm.project_energy_grad(sph)

        E     = _ws * E_smooth  + _wd * E_def  + _wp * E_project
        g_sph = _ws * g_smooth  + _wd * g_def  + _wp * g_project
        if w_bar > 0:
            E_bar, g_bar = barrier[0].value_grad(sph)
            E += w_bar * E_bar
            g_sph = g_sph + w_bar * g_bar
        grad  = mm.sphere_bwd(g_sph, pre, nrm, alpha=1)

        mm._last_E = E
        return E, grad

    mm.energy = patched_energy
    mm.energy_grad = patched_energy_grad

    if w_bar > 0:
        from scipy.optimize import fmin_l_bfgs_b
        from matchmaker.untangle import Barrier

        def barrier_minimisation(abc):
            """Replacement for mm.minimisation(): epsilon continuation, each stage warm-started."""
            barrier[0] = Barrier(mm.Smov, mm.Fmov)
            if barrier[0].n_bad_rest:
                print(f"barrier: {barrier[0].n_bad_rest} folded/degenerate rest triangles regularised")
            x = abc
            for eps in (0.1, 0.03, 0.01, 0.003):
                barrier[0].eps = eps
                mm.it = 0
                x, f, d = fmin_l_bfgs_b(mm.energy_grad, x0=x, callback=mm.iteration)
                print(f"barrier eps={eps}: folds={barrier[0].n_folds(mm.sphere(x))} "
                      f"nit={d['nit']} warnflag={d['warnflag']} energy={f:.6f}")
            return x

        mm.minimisation = barrier_minimisation

    mm.main(path_ref, path_mov, path_morph, out_dir, nsteps)


if __name__ == "__main__":
    main()
