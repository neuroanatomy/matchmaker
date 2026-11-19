"""Finder tag (colour label) reading and its exposure through /api/files."""
import plistlib
import subprocess
import sys
import pytest
from matchmaker.finder_tags import parse_tags, get_tags

XATTR = "com.apple.metadata:_kMDItemUserTags"


def test_parse_tags():
    raw = plistlib.dumps(["Red\n6", "Work\n4", "Plain", "Odd\n0"], fmt=plistlib.FMT_BINARY)
    assert parse_tags(raw) == [
        {"name": "Red", "color": "red"},
        {"name": "Work", "color": "blue"},
        {"name": "Plain", "color": None},
        {"name": "Odd", "color": None},
    ]


def test_parse_tags_garbage():
    assert parse_tags(b"not a plist") == []


@pytest.mark.skipif(sys.platform != "darwin", reason="Finder tags are macOS-only")
def test_api_files_reports_tags(client, tmp_path):
    tagged, plain = tmp_path / "tagged", tmp_path / "plain"
    tagged.mkdir(); plain.mkdir()
    hexval = plistlib.dumps(["Green\n2"], fmt=plistlib.FMT_BINARY).hex()
    subprocess.run(["xattr", "-wx", XATTR, hexval, str(tagged)], check=True)

    assert get_tags(tagged) == [{"name": "Green", "color": "green"}]
    assert get_tags(plain) == []

    entries = {e["name"]: e for e in client.get(f"/api/files?dir={tmp_path}").get_json()}
    assert entries["tagged"]["tags"] == [{"name": "Green", "color": "green"}]
    assert entries["plain"]["tags"] == []
