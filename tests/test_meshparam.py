"""Spherical parametrisation (port of the meshparam binary)."""
from pathlib import Path

import igl
import numpy as np
import pytest

from matchmaker.meshparam import _angle_from_laplace, spherical_parametrisation
from matchmaker.untangle import count_folds

MESHES = Path(__file__).parent.parent / "data/external/project/data/raw/meshes"


def test_angle_map_is_monotone_and_hits_the_poles():
    u = np.linspace(1, -1, 101)
    th = _angle_from_laplace(u)
    assert th[0] == 0 and abs(th[-1] - np.pi) < 1e-12
    assert np.all(np.diff(th) > 0)
    assert abs(_angle_from_laplace(0.0) - np.pi / 2) < 1e-12      # equator


@pytest.mark.skipif(not (MESHES / "F02_P0/mesh.ply").exists(), reason="test mesh missing")
@pytest.mark.parametrize("sid", ["F02_P0", "F06_P4"])
def test_parametrisation_is_a_fold_free_sphere(sid):
    V, F = igl.read_triangle_mesh(str(MESHES / sid / "mesh.ply"))
    P = spherical_parametrisation(V, F)
    r = np.linalg.norm(P - (V.min(0) + V.max(0)) / 2, axis=1)   # centred on the input bbox centre
    assert r.std() / r.mean() < 1e-6                    # all vertices on one sphere
    assert count_folds(P, F) == 0                        # an embedding
