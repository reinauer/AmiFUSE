"""Do not guess a rename source when open handles disagree."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from amifuse.fuse_fs import AmigaFuseFS


@pytest.mark.parametrize("entries", [
    {1: {"fh_addr": 1, "path": "/one", "opened_as": "/old"},
     2: {"dir_handle": True, "path": "/two", "opened_as": "/old"}},
    {1: {"fh_addr": 1, "path": "/one", "opened_as": "/old"},
     2: {"dir_handle": True, "path": "/old"}},
    {1: {"fh_addr": 1, "path": "/OLD"}},
])
def test_ambiguous_or_unrenamed_handle_keeps_source(monkeypatch, entries):
    fs = AmigaFuseFS(SimpleNamespace(_write_enabled=True,
                                    state=SimpleNamespace(crashed=False)))
    fs._winfsp = True
    fs._fh_cache = entries
    monkeypatch.setattr(fs, "_state_path", lambda path: path)
    rename = Mock(return_value=(-1, 0))
    monkeypatch.setattr(fs, "_rename_object", rename)
    assert fs.rename("/old", "/new") == 0
    rename.assert_called_once_with("/old", "/new")


@pytest.mark.parametrize("entries, new, logged", [
    # A first rename through a handle: its own handle, not moved yet.
    ({1: {"dir_handle": True, "path": "/DirA"}}, "/DirB",
     ["/DirA to /DirB: res1=-1 res2=0"]),
    # Two moved handles opened as the name: the source is not guessed.
    ({1: {"fh_addr": 1, "path": "/one", "opened_as": "/DirA"},
      2: {"dir_handle": True, "path": "/two", "opened_as": "/DirA"}}, "/DirB",
     ["/DirA open objects opened as it, not followed: ['/one', '/two'] moved=True",
      "/DirA to /DirB: res1=-1 res2=0"]),
    # Back to the open-time name with the handle not followed (#492).
    ({1: {"dir_handle": True, "path": "/DirC", "opened_as": "/DirA"},
      2: {"dir_handle": True, "path": "/DirB", "opened_as": "/DirA"}}, "/DirA",
     ["/DirA same name: nothing to rename; open objects opened as it, not "
      "followed: ['/DirB', '/DirC'] moved=True"]),
])
def test_debug_log_names_unfollowed_objects_where_they_matter(
        monkeypatch, capsys, entries, new, logged):
    """--debug lists the open objects rename() did not follow (#492).

    Only where they can explain a failure: a same-name rename, or a moved
    object it could not follow. A first rename has its own handle there.
    """
    fs = AmigaFuseFS(SimpleNamespace(_write_enabled=True,
                                    state=SimpleNamespace(crashed=False)))
    fs._winfsp = True
    fs._debug = True
    fs._fh_cache = entries
    monkeypatch.setattr(fs, "_state_path", lambda path: path)
    monkeypatch.setattr(fs, "_rename_object", Mock(return_value=(-1, 0)))
    monkeypatch.setattr(fs, "getattr", Mock())
    assert fs.rename("/DirA", new) == 0
    err = capsys.readouterr().err
    assert [line.removeprefix("[FUSE][rename] ")
            for line in err.splitlines()] == logged
