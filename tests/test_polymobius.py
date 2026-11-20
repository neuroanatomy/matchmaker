"""Polymobius morph: hand-written gradient, exact inverse, line fit, pipeline / server wiring."""
import json
import time
from pathlib import Path

import igl
import numpy as np
import pytest

from matchmaker import pipeline, polymobius as pm
from matchmaker.untangle import count_folds

ANN = Path(__file__).parent / "data/project/data/derived/annotations"
REF, MOV = ANN / "p8", ANN / "p4"


def _synthetic_pairs():
    """Two arcs; mov = a global Möbius map of ref plus a smooth bend."""
    t = np.linspace(-0.4, 0.4, 9)
    ref = {"a": pm.unit(np.c_[np.sin(t), 0.3 + 0 * t, np.cos(t)]),
           "b": pm.unit(np.c_[0.4 + 0 * t, np.sin(t), np.cos(t)])}
    M = pm.MobiusTransfo([0.05, -0.1, 0.2], [0.1, 0.0, 0.15])
    bend = lambda P: pm.unit(P + 0.04 * np.sin(3 * P[:, [1, 2, 0]]))
    return {k: (P, bend(M(P))) for k, P in ref.items()}


def _lines_error(tr, pairs):
    return np.degrees(np.concatenate([pm.geod(tr(P), Q) for P, Q in pairs.values()]))


def _energy_grad(tr, Q, wl, W, C):
    """Line energy of the flow from the nodes and its gradient, as in refinement_fit."""
    h, X, tape = 1 / tr.steps, tr.centres, []
    for _ in range(tr.steps):
        Xn, Zs, Zn = tr._step(X, W, C, h)
        tape.append((X, Zs, Zn))
        X = Xn
    E, g = pm.dist_energy(X, Q, wl)
    gW = gC = 0
    for X, Zs, Zn in reversed(tape):
        g, a, b = tr._step_vjp(X, Zs, Zn, W, C, h, g)
        gW, gC = gW + a, gC + b
    return E, gW, gC


@pytest.mark.parametrize("rk", [1, 2, 4])
def test_flow_gradient_matches_finite_differences(rk):
    pairs = _synthetic_pairs()
    tr = pm.local_fit(pairs, pm.global_fit(pairs), rk=rk)
    Q = np.concatenate([q for _, q in pairs.values()])
    wl = np.full(len(Q), 1 / len(Q))
    E, gW, gC = _energy_grad(tr, Q, wl, tr.W, tr.C)
    rng = np.random.default_rng(0)
    for _ in range(3):
        dW, dC = rng.standard_normal(tr.W.shape), rng.standard_normal(tr.C.shape)
        h = 1e-6
        fd = (_energy_grad(tr, Q, wl, tr.W + h * dW, tr.C + h * dC)[0]
              - _energy_grad(tr, Q, wl, tr.W - h * dW, tr.C - h * dC)[0]) / (2 * h)
        assert np.isclose(np.sum(gW * dW) + np.sum(gC * dC), fd, rtol=1e-5, atol=1e-10)


def test_inverse_is_exact():
    pairs = _synthetic_pairs()
    tr = pm.refinement_fit(pairs, pm.local_fit(pairs, pm.global_fit(pairs)), iters=20)
    X = pm.unit(np.random.default_rng(0).standard_normal((500, 3)))
    assert np.degrees(pm.geod(tr.inverse(tr(X)), X)).max() < 0.05


def test_refinement_fits_lines_better_than_local_fit():
    pairs = _synthetic_pairs()
    loc = pm.local_fit(pairs, pm.global_fit(pairs))
    ref = pm.refinement_fit(pairs, loc)
    assert _lines_error(ref, pairs).mean() < 0.1 < _lines_error(loc, pairs).mean()
    assert np.array_equal(loc.W, pm.local_fit(pairs, pm.global_fit(pairs)).W)  # loc left untouched


def test_unknown_method_is_rejected(client, tmp_path):
    with pytest.raises(ValueError):
        pipeline.run_morph(str(REF / "sphere.ply"), [], [], str(tmp_path), method="nope")
    r = client.post("/api/morph", json={"ref_sphere": str(REF / "sphere.ply"), "out_dir": str(tmp_path),
                                        "sulci_ref": [{}], "sulci_mov": [{}], "method": "nope"})
    assert r.status_code == 400


@pytest.mark.slow
def test_lines_fitted_on_project_data():
    R_ref, R_mov = pm.read_rotation(REF / "rotation.txt"), pm.read_rotation(MOV / "rotation.txt")
    sul = lambda d: json.loads((d / "sulci.json").read_text())
    pairs = pm.pair_lines(pm.sulci_lines(sul(REF), R_ref), pm.sulci_lines(sul(MOV), R_mov))
    tr = pm.refinement_fit(pairs, pm.local_fit(pairs, pm.global_fit(pairs)))
    e = _lines_error(tr, pairs)
    assert e.mean() < 0.1 and e.max() < 0.5


@pytest.mark.slow
def test_run_morph_polymobius_is_fold_free(tmp_path):
    sul = lambda d: json.loads((d / "sulci.json").read_text())
    r = pipeline.run_morph(str(REF / "sphere.ply"), sul(REF), sul(MOV), str(tmp_path / "m"),
                           rot_ref_path=str(REF / "rotation.txt"), rot_mov_path=str(MOV / "rotation.txt"),
                           method="polymobius")
    V, F = igl.read_triangle_mesh(r["morph_sphere_path"])
    assert not np.isnan(V).any() and np.allclose(np.linalg.norm(V, axis=1), 1, atol=1e-5)
    assert r["folds_after"] == 0 and count_folds(V, F) == 0


@pytest.mark.slow
def test_morph_endpoint_polymobius_end_to_end(client, tmp_path):
    sul = lambda d: json.loads((d / "sulci.json").read_text())
    out = tmp_path / "m"
    r = client.post("/api/morph", json={"ref_sphere": str(REF / "sphere.ply"), "out_dir": str(out),
                                        "sulci_ref": sul(REF), "sulci_mov": sul(MOV), "method": "polymobius",
                                        "rot_ref_path": str(REF / "rotation.txt"),
                                        "rot_mov_path": str(MOV / "rotation.txt")})
    assert r.status_code == 200
    job_id, deadline, d = r.get_json()["job_id"], time.time() + 120, {"status": "queued"}
    while time.time() < deadline and d["status"] not in ("done", "error"):
        time.sleep(1)
        d = client.get(f"/api/jobs/{job_id}").get_json()
    assert d["status"] == "done", d.get("error")
    assert (out / "morph.sphere.ply").exists()
