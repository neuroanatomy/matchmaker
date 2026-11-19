"""Fold-free trajectory options wired into pipeline.run_trajectory / the server."""
import json
from pathlib import Path

import pytest

from matchmaker import pipeline

PROJECT = Path(__file__).parent / "data/project"
SEQ = ["p8", "p4", "p0"]   # oldest first; matches p4_as_p8 and p0_as_p4 exist
pytestmark = pytest.mark.skipif(not (PROJECT / "data/derived/matches/p0_as_p4").exists(),
                                reason="test project missing")


def _folds(out):
    return json.loads((Path(out) / "params.json").read_text())["folds_per_frame"]


@pytest.fixture(scope="module")
def plain_project(tmp_path_factory):
    """Copy of the test project whose matches were made WITHOUT the fold barrier (original energy)."""
    import shutil
    from matchmaker import cli_match
    root = tmp_path_factory.mktemp("plain") / "project"
    shutil.copytree(PROJECT, root)
    shutil.rmtree(root / "data/derived/matches")
    meshes = root / "data/raw/meshes"
    for ref, mov in zip(SEQ, SEQ[1:]):
        cli_match.sys.argv = ["matchmaker-match", str(meshes / ref / "mesh.ply"), str(meshes / mov / "mesh.ply"),
                              "--w-bar", "0"]
        cli_match.main()
    return root


def test_chain_has_folds_without_untangling_and_none_with(plain_project, tmp_path):
    pipeline.run_trajectory(plain_project, SEQ, tmp_path / "plain", untangle=False)
    pipeline.run_trajectory(plain_project, SEQ, tmp_path / "fixed", untangle=True)
    assert sum(_folds(tmp_path / "plain")) > 0       # inversion / composition create folds
    assert _folds(tmp_path / "fixed") == [0, 0]
    params = json.loads((tmp_path / "fixed/params.json").read_text())
    assert params["untangle"] is True and params["untangle_log"]


def test_chain_from_barrier_matches_is_fold_free(tmp_path):
    """The shipped matches were made with the barrier on: no folds even without untangling."""
    pipeline.run_trajectory(PROJECT, SEQ, tmp_path / "t", untangle=False)
    assert _folds(tmp_path / "t") == [0, 0]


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
    monkeypatch.setattr("sys.argv", ["matchmaker-match", str(meshes / "p0/mesh.ply"),
                                     str(meshes / "p4/mesh.ply"), "--out-dir", str(out), "--w-bar", "0.1"])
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
        cli_trajectory.main([str(PROJECT), "p0", "p8", "--out-dir", str(tmp_path / "x")])
    assert "p8_as_p0" in str(e.value)
