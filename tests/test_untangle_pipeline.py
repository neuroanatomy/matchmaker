"""Fold-free trajectory options wired into pipeline.run_trajectory / the server."""
import json
from pathlib import Path

import pytest

from matchmaker import pipeline

PROJECT = Path(__file__).parent.parent / "data/external/project"
SEQ = ["F06_P4", "F02_P0", "F10_P8"]   # matches F02_P0_as_F06_P4 and F10_P8_as_F02_P0 exist
pytestmark = pytest.mark.skipif(not (PROJECT / "data/derived/matches/F02_P0_as_F06_P4").exists(),
                                reason="test project missing")


def _folds(out):
    return json.loads((Path(out) / "params.json").read_text())["folds_per_frame"]


def test_chain_has_folds_without_untangling_and_none_with(tmp_path):
    pipeline.run_trajectory(PROJECT, SEQ, tmp_path / "plain", untangle=False)
    pipeline.run_trajectory(PROJECT, SEQ, tmp_path / "fixed", untangle=True)
    assert sum(_folds(tmp_path / "plain")) > 0
    assert _folds(tmp_path / "fixed") == [0, 0]
    params = json.loads((tmp_path / "fixed/params.json").read_text())
    assert params["untangle"] is True and params["untangle_log"]


def test_joint_mode_is_fold_free_and_writes_frames(tmp_path):
    out = tmp_path / "joint"
    r = pipeline.run_trajectory(PROJECT, SEQ, out, mode="joint", joint_K=50)
    assert r["n_frames"] == len(SEQ)
    assert _folds(out) == [0, 0]
    params = json.loads((out / "params.json").read_text())
    assert params["mode"] == "joint" and params["joint_K"] == 50
    for i in range(len(SEQ)):
        assert (out / "trajectory" / f"{i * 2}.ply").exists()


def test_post_trajectory_rejects_unknown_mode(client, tmp_path):
    r = client.post("/api/trajectory", json={"project_root": str(tmp_path), "seq": ["a", "b"], "mode": "nope"})
    assert r.status_code == 400


def test_match_with_barrier_is_fold_free(tmp_path, monkeypatch):
    from matchmaker import cli_match
    meshes = PROJECT / "data/raw/meshes"
    out = tmp_path / "match"
    monkeypatch.setattr("sys.argv", ["matchmaker-match", str(meshes / "F02_P0/mesh.ply"),
                                     str(meshes / "F06_P4/mesh.ply"), "--out-dir", str(out), "--w-bar", "0.1"])
    cli_match.main()
    match = json.loads((out / "params.json").read_text())["match"]
    assert match["w_bar"] == 0.1 and match["folds"] == 0


def test_trajectory_cli(tmp_path):
    from matchmaker import cli_trajectory
    out = tmp_path / "t"
    cli_trajectory.main([str(PROJECT), *SEQ, "--out-dir", str(out)])
    assert _folds(out) == [0, 0]
    assert (out / "trajectory" / "0.ply").exists()


def test_trajectory_cli_reports_missing_matches(tmp_path):
    from matchmaker import cli_trajectory
    with pytest.raises(SystemExit) as e:
        cli_trajectory.main([str(PROJECT), "F06_P4", "F10_P8", "--out-dir", str(tmp_path / "x")])
    assert "F10_P8_as_F06_P4" in str(e.value)
