"""The reminder for when the published image falls behind main (scripts/check-release.sh)."""

from __future__ import annotations

import os
import shutil
import subprocess
import time
import tomllib
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DAY = 86400


@pytest.fixture()
def repo(tmp_path):
    (tmp_path / "scripts").mkdir()
    shutil.copy(REPO / "scripts" / "check-release.sh", tmp_path / "scripts")

    def git(*args, days_ago=0):
        when = f"{int(time.time()) - days_ago * DAY} +0000"
        env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when, "GIT_CONFIG_GLOBAL": os.devnull}
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                        "-c", "tag.gpgsign=false", *args], cwd=tmp_path, env=env, check=True, capture_output=True)

    def commit(path, days_ago):
        f = tmp_path / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(str(time.time_ns()))
        git("add", "-A")
        git("commit", "-m", path, days_ago=days_ago)

    def check():
        r = subprocess.run(["bash", "scripts/check-release.sh"], cwd=tmp_path, capture_output=True, text=True)
        return r.returncode, r.stdout

    git("init", "-b", "main")
    commit("client/app.py", 60)
    return git, commit, check


def test_no_release_yet_is_an_error(repo):
    assert repo[2]()[0] == 2


def test_up_to_date(repo):
    git, commit, check = repo
    git("tag", "v0.9.0")
    commit("README.md", 40)  # not something people run
    assert check()[0] == 0


def test_recent_changes_can_wait(repo):
    git, commit, check = repo
    git("tag", "v0.9.0")
    commit("client/app.py", 13)
    assert check()[0] == 0


def test_old_changes_need_a_release(repo):
    git, commit, check = repo
    git("tag", "v0.9.0")
    commit("studio/m2lab/a.py", 20)
    commit("client/app.py", 1)
    code, said = check()
    assert code == 10
    assert "since v0.9.0: 2" in said and "20 day(s)" in said
    git("tag", "v0.10.0")  # newer than v0.9.0, although it sorts before it as text
    assert check()[0] == 0


def test_the_version_is_the_same_everywhere():
    from m2lab import __version__

    assert tomllib.loads((REPO / "studio" / "pyproject.toml").read_text())["project"]["version"] == __version__
    lock = tomllib.loads((REPO / "studio" / "uv.lock").read_text())
    assert next(p for p in lock["package"] if p["name"] == "m2lab-studio")["version"] == __version__
