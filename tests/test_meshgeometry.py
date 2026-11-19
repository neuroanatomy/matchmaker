"""Curvature maps / sphere smoothing (port of the meshgeometry binary)."""
import gzip
from pathlib import Path

import igl
import numpy as np
import pytest

from matchmaker import pipeline
from matchmaker.meshgeometry import curvature_maps, smooth_sphere
from matchmaker.meshparam import spherical_parametrisation

PROJECT = Path(__file__).parent.parent / "data/external/project/data"
pytestmark = pytest.mark.skipif(not (PROJECT / "raw/meshes/F02_P0/mesh.ply").exists(), reason="test data missing")


def _read_txt1(path):
    lines = gzip.open(path, "rt").read().split("\n")
    return np.array([float(x) for x in lines[1:] if x.strip()])


@pytest.mark.parametrize("sid", ["F02_P0", "F06_P4", "F10_P8"])
def test_curvature_matches_binary_output_saved_in_the_project(sid):
    """The annotation files were produced by the old meshgeometry binary."""
    V, F = igl.read_triangle_mesh(str(PROJECT / "raw/meshes" / sid / "mesh.ply"))
    curv, sulc = curvature_maps(V, F)
    ann = PROJECT / "derived/annotations" / sid
    assert np.abs(curv - _read_txt1(ann / "curv.txt.gz")).max() < 1e-4
    assert np.abs(sulc - _read_txt1(ann / "sulc.txt.gz")).max() < 1e-4


def test_compute_curvature_writes_txt1_files(tmp_path):
    out = pipeline.compute_curvature(str(PROJECT / "raw/meshes/F02_P0/mesh.ply"), out_dir=tmp_path)
    n = len(igl.read_triangle_mesh(str(PROJECT / "raw/meshes/F02_P0/mesh.ply"))[0])
    for key in ("curv_path", "sulc_path"):
        header = gzip.open(out[key], "rt").readline().split()
        assert header == [str(n), "1", "3"]


def test_smooth_sphere_is_a_unit_sphere():
    V, F = igl.read_triangle_mesh(str(PROJECT / "raw/meshes/F02_P0/mesh.ply"))
    S = smooth_sphere(spherical_parametrisation(V, F), F, n_iter=200)
    assert np.allclose(np.linalg.norm(S, axis=1), 1.0, atol=1e-6)
