"""Fold barrier / untangler: gradient correctness and fold removal."""
from pathlib import Path

import igl
import numpy as np
import pytest

from matchmaker.untangle import Barrier, count_folds, untangle

SPHERE = Path(__file__).parent.parent / "data/external/project/data/derived/annotations/F02_P0/sphere.ply"
pytestmark = pytest.mark.skipif(not SPHERE.exists(), reason="test sphere missing")


def _sphere():
    V, F = igl.read_triangle_mesh(str(SPHERE))
    V = V.astype(np.float64)
    return V / np.linalg.norm(V, axis=1)[:, None], F.astype(np.int64)


def _tangle(V, F, n=15, amp=0.25, seed=0):
    """Shove a few vertices far enough to flip triangles."""
    rng = np.random.default_rng(seed)
    W = V.copy()
    idx = rng.choice(len(V), n, replace=False)
    W[idx] += amp * rng.standard_normal((n, 3))
    return W / np.linalg.norm(W, axis=1)[:, None]


def test_barrier_gradient_matches_finite_differences():
    V, F = _sphere()
    W = _tangle(V, F)
    bar = Barrier(V, F, eps=0.05)
    E, g = bar.value_grad(W)
    assert np.isfinite(E) and np.isfinite(g).all()
    rng = np.random.default_rng(1)
    for _ in range(3):
        d = rng.standard_normal(W.shape)
        d /= np.linalg.norm(d)
        h = 1e-6
        fd = (bar.value_grad(W + h * d)[0] - bar.value_grad(W - h * d)[0]) / (2 * h)
        assert abs(fd - (g * d).sum()) < 1e-3 * max(1.0, abs(fd))  # energy is very stiff near folds


def test_barrier_finite_on_tangled_input_and_counts_folds():
    V, F = _sphere()
    W = _tangle(V, F)
    bar = Barrier(V, F)
    assert bar.n_folds(V) == 0
    assert bar.n_folds(W) == count_folds(W, F) > 0
    assert np.isfinite(bar.value_grad(W)[0])


def test_untangle_removes_folds_and_leaves_clean_input_alone():
    V, F = _sphere()
    X, info = untangle(V, F)
    assert info["folds_before"] == 0 and np.array_equal(X, V)
    W = _tangle(V, F)
    n0 = count_folds(W, F)
    assert n0 > 0
    Y, info = untangle(W, F)
    assert info["folds_after"] == 0 and count_folds(Y, F) == 0
    assert np.allclose(np.linalg.norm(Y, axis=1), 1.0)
