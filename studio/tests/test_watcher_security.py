import os

from m2lab.settings import load_settings
from m2lab.watcher import safe_entries


def test_symlinks_traversal_types_and_sizes(env, tmp_path):
    s = load_settings()
    s.max_file_mb = 1
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret")
    os.symlink(secret, s.inbox / "link.txt")
    (s.inbox / "pkg").mkdir()
    os.symlink(tmp_path, s.inbox / "pkg" / "escape")
    (s.inbox / "pkg" / "ok.txt").write_text("hello")
    (s.inbox / "pkg" / "run.exe").write_bytes(b"MZ")
    (s.inbox / "pkg" / "big.txt").write_bytes(b"a" * (2 * 1024 * 1024))
    (s.inbox / "pkg" / ".hidden.txt").write_text("x")
    (s.inbox / "pkg" / "~$lock.docx").write_text("x")

    files, skipped = safe_entries(s, s.inbox / "link.txt")
    assert files == [] and "symbolic" in skipped[0]
    files, skipped = safe_entries(s, s.inbox / "pkg")
    assert [r for _, r in files] == ["pkg/ok.txt"]
    joined = " ".join(skipped)
    assert "run.exe" in joined and "big.txt" in joined
    assert "secret" not in " ".join(a for a, _ in files)


def test_file_limit(env):
    s = load_settings()
    s.max_files_per_job = 3
    (s.inbox / "many").mkdir()
    for i in range(6):
        (s.inbox / "many" / f"f{i}.txt").write_text("x")
    files, skipped = safe_entries(s, s.inbox / "many")
    assert len(files) == 3 and skipped


def test_jobs_interrupted_by_a_restart_run_again(env):
    """A job mid-way when the app stopped used to stay "Saving results..." forever."""
    from m2lab.watcher import Inbox

    s = load_settings()
    (s.inbox / "paper.txt").write_text("hello")
    inbox = Inbox(s, pipeline_factory=lambda: None)
    first = inbox.submit(s.inbox / "paper.txt")
    inbox.ledger.set_status(first, "publishing")
    inbox.ledger.create_job("gone-job", str(s.inbox / "deleted.txt"), "deleted.txt", "fp-gone")
    inbox.ledger.set_status("gone-job", "thinking")
    inbox.ledger.create_job("paused", str(s.inbox / "paper.txt"), "paper.txt", "fp-paused")
    inbox.ledger.set_status("paused", "needs_review")

    assert sorted(inbox.recover_interrupted()) == sorted([first, "gone-job"])
    assert inbox.ledger.get_job(first)["status"] == "failed"
    assert "run again" in inbox.ledger.get_job(first)["status_detail"]
    assert "no longer in the inbox" in inbox.ledger.get_job("gone-job")["status_detail"]
    assert inbox.ledger.get_job("paused")["status"] == "needs_review"  # reviews resume from their checkpoint
    again = inbox.submit(s.inbox / "paper.txt")  # no longer blocked as "already processed"
    assert again and inbox.ledger.get_job(again)["status"] == "queued"
