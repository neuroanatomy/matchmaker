import pytest
from matchmaker.server import create_app



@pytest.fixture
def app(tmp_path):
    application = create_app(str(tmp_path))
    application.config["TESTING"] = True
    return application


@pytest.fixture
def client(app):
    return app.test_client()


def _tree_digest(root):
    import hashlib
    from pathlib import Path
    h = hashlib.sha256()
    for f in sorted(p for p in Path(root).rglob("*") if p.is_file() and p.name != ".DS_Store"):
        h.update(str(f.relative_to(root)).encode())
        h.update(f.read_bytes())
    return h.hexdigest()


@pytest.fixture(scope="session", autouse=True)
def test_data_is_never_modified():
    """tests/data is tracked in git: no test may write into it (use tmp_path copies)."""
    from pathlib import Path
    root = Path(__file__).parent / "data"
    before = _tree_digest(root)
    yield
    assert _tree_digest(root) == before, "a test modified tests/data (work on a copy instead)"
