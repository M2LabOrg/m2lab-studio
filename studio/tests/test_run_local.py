"""scripts/run-local.sh and the CLI steer clear of SQLite 3.51.0 and 3.51.1, which can freeze Studio."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from m2lab import cli

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "run-local.sh"
FAULTY = "import sqlite3; sqlite3.sqlite_version_info = (3, 51, 1); sqlite3.sqlite_version = '3.51.1'\n"
# Stands in for uv: `uv venv` links to a healthy Python, `uv pip install` adds a fake m2lab.
UV = f"""#!/bin/bash
echo "$UV_PYTHON_PREFERENCE $*" >> "$HOME/uv.log"
[ -z "$UV_FAILS" ] || exit 1
if [ "$1" = venv ]; then
  for venv; do :; done
  mkdir -p "$venv/bin"
  printf '#!/bin/bash\\nexec "{sys.executable}" "$@"\\n' > "$venv/bin/python"
  chmod +x "$venv/bin/python"
else
  [ -z "$PIP_FAILS" ] || exit 1
  printf '#!/bin/bash\\necho STARTED\\n' > .venv/bin/m2lab
  chmod +x .venv/bin/m2lab
fi
"""

pytestmark = pytest.mark.skipif(os.name == "nt", reason="needs bash")


def _exe(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


def _faulty_python(tmp: Path, path: Path) -> None:
    site = tmp / "faulty"
    site.mkdir(exist_ok=True)
    (site / "sitecustomize.py").write_text(FAULTY)
    _exe(path, f'#!/bin/bash\nPYTHONPATH="{site}" exec "{sys.executable}" "$@"\n')


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    for d in ("scripts", "client", "studio"):
        (root / d).mkdir(parents=True)
    # Hide any healthy Python this computer has in the fixed places the script looks
    script = SCRIPT.read_text().replace("/opt/homebrew/bin/", "/nowhere/").replace("/usr/local/bin/", "/nowhere/")
    (root / "scripts/run-local.sh").write_text(script)
    (root / "client/requirements.txt").touch()
    (root / "studio/pyproject.toml").touch()
    # Every Python the script looks for by name is the faulty one
    for name in ("python3", "python3.11", "python3.12", "python3.13"):
        _faulty_python(tmp_path, tmp_path / "bin" / name)
    return root


def _run(repo: Path, **env) -> subprocess.CompletedProcess:
    home = repo.parent
    return subprocess.run(
        ["/bin/bash", "scripts/run-local.sh", "--no-browser", "--port", "0"], cwd=repo, text=True, stdin=subprocess.DEVNULL,
        capture_output=True, timeout=60, env={"HOME": str(home), "PATH": f"{home}/bin:/usr/bin:/bin", **env})


def _old_venv(repo: Path) -> None:
    _faulty_python(repo.parent, repo / ".venv/bin/python")
    _exe(repo / ".venv/bin/m2lab", "#!/bin/bash\necho STARTED OLD\n")


def test_faulty_venv_is_replaced_with_uvs_own_python(repo):
    _old_venv(repo)
    _exe(repo.parent / "bin/uv", UV)
    r = _run(repo)
    assert r.returncode == 0, r.stderr
    assert "Replacing it" in r.stdout and r.stdout.rstrip().endswith("STARTED")
    assert (repo.parent / "uv.log").read_text().startswith("only-managed venv")
    assert not (repo / ".venv-replaced").exists()
    assert "Replacing it" not in _run(repo).stdout  # once is enough


@pytest.mark.parametrize("failure", ["UV_FAILS", "PIP_FAILS"])
def test_old_venv_comes_back_if_the_new_one_fails(repo, failure):
    _old_venv(repo)
    _exe(repo.parent / "bin/uv", UV)
    r = _run(repo, **{failure: "1"})
    assert r.returncode != 0
    assert "previous one was put back" in r.stdout
    assert "OLD" in (repo / ".venv/bin/m2lab").read_text()
    assert not (repo / ".venv-replaced").exists()


def test_first_run_with_only_a_faulty_python_explains(repo):
    r = _run(repo)
    assert r.returncode == 1
    assert "brew upgrade sqlite" in r.stdout and not (repo / ".venv").exists()


def test_cli_warns_only_about_the_faulty_versions(monkeypatch):
    for version, warns in (((3, 50, 4), False), ((3, 51, 0), True), ((3, 51, 1), True), ((3, 51, 2), False)):
        monkeypatch.setattr(sqlite3, "sqlite_version_info", version)
        assert bool(cli.sqlite_warning()) is warns
