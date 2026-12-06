"""matchmaker.helpers: sulci <-> polylines converters and the vorpalite remesher."""
import json
import os
from pathlib import Path

import numpy as np
import pytest

from matchmaker.helpers import remesh as remesh_mod
from matchmaker.helpers import sulci_lines as sl

PROJECT = Path(__file__).parent / "data/project/data"
MESH = PROJECT / "raw/meshes/p0/mesh.ply"
ANN = PROJECT / "derived/annotations/p0"
needs_data = pytest.mark.skipif(not MESH.exists(), reason="test data missing")


@needs_data
def test_sulci_to_lines_and_back_round_trips(tmp_path):
    lines = sl.sulci_to_lines(MESH, ANN / "sphere.ply", ANN / "sulci.json", tmp_path, name="m")
    sulci = json.load(open(ANN / "sulci.json"))
    assert [l["name"] for l in lines] == [s["name"] for s in sulci]
    assert (tmp_path / "m.ply").exists() and (tmp_path / "m.parts.json").exists()
    assert all(len(l["vertices"]) >= 2 for l in lines)

    out = tmp_path / "back.json"
    back = sl.lines_to_sulci(MESH, ANN / "sphere.ply", tmp_path / "m.parts.json", out)
    assert [b["name"] for b in back] == [s["name"] for s in sulci]
    # every recovered anchor lies on the original landmark curve (up to the Bezier sampling step)
    for orig, new in zip(sulci, back):
        curve = np.array(sl.flatten_path0(orig["path0"], 0.005))
        for p in new["path0"]:
            d = np.linalg.norm(curve - [p["px"], p["py"]], axis=1).min()
            assert d < 0.03, f"{orig['name']}: anchor {d:.3f} rad from the original curve"


def test_flatten_path0_samples_only_curved_segments():
    def anchor(px, py, ix=0, iy=0, ox=0, oy=0):
        return dict(px=px, py=py, ix=ix, iy=iy, ox=ox, oy=oy)

    straight = [anchor(0, 0), anchor(1, 0), anchor(1, 1)]
    np.testing.assert_array_equal(sl.flatten_path0(straight, 0.03), [[0, 0], [1, 0], [1, 1]])

    mixed = [anchor(0, 0), anchor(1, 0, ox=0.2, oy=0.3), anchor(2, 0)]    # only segment 2 is curved
    pts = np.array(sl.flatten_path0(mixed, 0.1))
    np.testing.assert_array_equal(pts[:2], [[0, 0], [1, 0]])
    assert len(pts) > 5 and pts[2:-1, 1].max() > 0.05
    np.testing.assert_array_equal(pts[-1], [2, 0])


@needs_data
def test_cli_entry_points(tmp_path):
    sl.main_sulci_to_lines(["--mesh", str(MESH), "--sphere", str(ANN / "sphere.ply"),
                            "--sulci", str(ANN / "sulci.json"), "--out-dir", str(tmp_path)])
    sl.main_lines_to_sulci(["--mesh", str(MESH), "--sphere", str(ANN / "sphere.ply"),
                            "--lines", str(tmp_path / "mesh.parts.json"), "--out", str(tmp_path / "s.json")])
    assert (tmp_path / "s.json").exists()


def test_remesh_explains_missing_vorpalite(monkeypatch, tmp_path):
    monkeypatch.delenv("VORPALITE_DIR", raising=False)
    with pytest.raises(SystemExit) as e:
        remesh_mod.main([str(tmp_path), str(tmp_path / "out"), "1000"])
    assert "VORPALITE_DIR" in str(e.value)
    with pytest.raises(FileNotFoundError):
        remesh_mod._find_vorpalite(str(tmp_path))      # a folder without bin/vorpalite


@pytest.mark.skipif(not os.environ.get("VORPALITE_DIR"), reason="needs GraphiteThree (set VORPALITE_DIR)")
def test_remesh_with_vorpalite(tmp_path):
    import gzip, shutil
    src = tmp_path / "src"
    src.mkdir()
    for name, path in (("surf.ply.gz", MESH), ("surf.sphere.ply.gz", ANN / "sphere.ply")):
        with open(path, "rb") as f, gzip.open(src / name, "wb") as g:
            shutil.copyfileobj(f, g)
    for f in ("rotation.txt", "sulci.json"):
        shutil.copy(ANN / f, src / f)
    info = remesh_mod.remesh(src, tmp_path / "out", 1500)
    assert info["folds_out_sphere"] == 0 and info["n_out"] > 0
