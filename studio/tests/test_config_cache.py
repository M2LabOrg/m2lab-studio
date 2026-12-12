"""Policy and saved settings are cached, but a changed file is always re-read."""

import json
import os

from m2lab import policy as pol
from m2lab import settings as st


def _bump(path):
    s = path.stat()
    os.utime(path, ns=(s.st_atime_ns, s.st_mtime_ns + 1_000_000_000))


def test_policy_cache_sees_edits_and_returns_copies(tmp_path):
    p = tmp_path / "policy.yaml"
    p.write_text(json.dumps({"mode": "offline"}))
    a = pol.load_policy(p)
    assert a["mode"] == "offline"
    a["mode"] = "tampered"
    assert pol.load_policy(p)["mode"] == "offline"  # a caller's change does not leak
    p.write_text(json.dumps({"mode": "local-only"}))
    _bump(p)
    assert pol.load_policy(p)["mode"] == "local-only"


def test_policy_cache_handles_deleted_file(tmp_path):
    p = tmp_path / "policy.yaml"
    p.write_text(json.dumps({"mode": "offline"}))
    assert pol.load_policy(p)["mode"] == "offline"
    p.unlink()
    assert pol.load_policy(p)["mode"] == pol.DEFAULT_POLICY["mode"]


def test_saved_settings_cache_sees_edits(tmp_path):
    f = tmp_path / ".state" / "settings.json"
    f.parent.mkdir()
    f.write_text(json.dumps({"hitl": "always"}))
    assert st._read_file_settings(tmp_path)["hitl"] == "always"
    f.write_text(json.dumps({"hitl": "off"}))
    _bump(f)
    assert st._read_file_settings(tmp_path)["hitl"] == "off"
    f.write_text("not json")
    _bump(f)
    assert st._read_file_settings(tmp_path) == {}
