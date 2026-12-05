import os
import stat
from pathlib import Path
from zipfile import ZipFile, ZipInfo

import pytest


def test_mosquitto_detection_and_cleanup_preserve_topic_wildcards_and_crlf():
    from codereplay.files import language
    from codereplay.transforms import comment_cleanup
    assert language('broker/mosquitto/acl') == 'mosquitto'
    assert language('broker/mosquitto/mosquitto.conf') == 'mosquitto'
    assert language('unrelated/acl') == 'opaque'
    source = b'# tutorial header\r\nlistener 1883\r\n  # extra heading\r\ntopic read room/#\r\npassword_file /tmp/broker#value\r\n'
    result, report = comment_cleanup(source, 'mosquitto', 'utf-8', 'ordinary')
    assert result == b'listener 1883\r\ntopic read room/#\r\npassword_file /tmp/broker#value\r\n'
    assert sum(r['status'] == 'removed' for r in report) == 2


def test_gitignore_cleanup_keeps_escaped_hashes_and_git_matching(tmp_path):
    from codereplay.files import language
    from codereplay.transforms import comment_cleanup
    from codereplay.history import Git
    source = b'# tutorial header\n*.pyc\n\\#literal\n #spacepattern\n'
    assert language('.gitignore') == 'gitignore'
    result, _ = comment_cleanup(source, 'gitignore', 'utf-8', 'ordinary')
    assert result == b'*.pyc\n\\#literal\n #spacepattern\n'
    git = Git();git.run(tmp_path, ['init','-q'])
    path=tmp_path/'.gitignore';path.write_bytes(source)
    examples=b'cache.pyc\n#literal\n #spacepattern\nother.py\n'
    before=git.run(tmp_path,['check-ignore','--no-index','--stdin'],examples)
    path.write_bytes(result)
    assert git.run(tmp_path,['check-ignore','--no-index','--stdin'],examples)==before

from codereplay.files import Store, extract_zip, safe_path
from codereplay.models import ReplayError


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/drive", "a/../../x", "a\\b", ".git/config", "a/.GIT/config", "a//b"])
def test_zip_rejects_unsafe_paths(tmp_path, name):
    z = tmp_path / "bad.zip"
    with ZipFile(z, "w") as out:
        out.writestr(name, b"bad")
    with pytest.raises(ReplayError):
        extract_zip(z, tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_zip_links_and_limits(tmp_path):
    z = tmp_path / "bad.zip"
    with ZipFile(z, "w") as out:
        info = ZipInfo("link")
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        out.writestr(info, b"../outside")
    with pytest.raises(ReplayError):
        extract_zip(z, tmp_path / "out")
    with pytest.raises(ReplayError, match="limit"):
        extract_zip(z, tmp_path / "out", max_bytes=1)


def test_snapshot_roundtrip_bytes_modes_links_and_findings(tmp_path):
    src = tmp_path / "source"
    src.mkdir()
    (src / "bom.py").write_bytes(b"\xef\xbb\xbfx = 1\r\n")
    (src / "latin.py").write_bytes(b"# coding: latin-1\nname = 'caf\xe9'")
    (src / "raw.bin").write_bytes(bytes(range(256)))
    (src / "script").write_bytes(b"#!/bin/sh\necho ok")
    os.chmod(src / "script", 0o755)
    (src / "link").symlink_to("raw.bin")
    (src / ".env").write_bytes(b"LOCAL_SETTING=example")
    (src / ".git").mkdir()
    (src / ".git/config").write_text("excluded")
    store = Store(tmp_path / "store")
    snap = store.scan(src)
    store.materialize(snap, tmp_path / "copy")
    copy = store.scan(tmp_path / "copy")
    assert snap.tree_hash == copy.tree_hash
    assert snap.findings == ({"path": ".env", "rule": "sensitive_filename"},)
    assert snap.exclusions == ({"path": ".git", "reason": "git_metadata"},)
    assert (tmp_path / "copy/bom.py").read_bytes() == (src / "bom.py").read_bytes()
    assert os.readlink(tmp_path / "copy/link") == "raw.bin"
    assert store.load_snapshot(snap.tree_hash) == snap
    with pytest.raises(ReplayError):
        store.materialize(snap, src)


def test_store_detects_tampering(tmp_path):
    store = Store(tmp_path / "store")
    key = store.put(b"original")
    os.chmod(store.root / "blobs" / key, 0o644)
    (store.root / "blobs" / key).write_bytes(b"changed")
    with pytest.raises(ReplayError, match="corruption"):
        store.get(key)


def test_safe_path_rejects_link_parent(tmp_path):
    (tmp_path / "link").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ReplayError):
        safe_path(tmp_path, "link/file")


def test_zip_duplicate_and_no_overwrite(tmp_path):
    z = tmp_path / "dup.zip"
    with ZipFile(z, "w") as out:
        out.writestr("A.py", b"a")
        out.writestr("a.py", b"b")
    with pytest.raises(ReplayError, match="colliding"):
        extract_zip(z, tmp_path / "out")
    (tmp_path / "out").mkdir()
    with pytest.raises(ReplayError, match="must not exist"):
        extract_zip(z, tmp_path / "out")


def test_composed_link_escape_is_rejected(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    (root / "base").symlink_to(".", target_is_directory=True)
    (root / "escape").symlink_to("base/../outside")
    store = Store(tmp_path / "store")
    with pytest.raises(ReplayError, match="chain escapes"):
        store.scan(root)
