"""Regression tests for the high-severity code scanning findings."""

import socket
import time

import pytest

from m2lab import local_models as lm
from m2lab.expenses import Expenses
from m2lab.extract.receipts import amounts, parse_amount
from m2lab.paths import inside


@pytest.mark.parametrize("name", ["..", ".", "", "../x", "a/../../x", "/etc/passwd"])
def test_inside_refuses_a_way_out(tmp_path, name):
    with pytest.raises(ValueError):
        inside(tmp_path / "root", name)


def test_inside_keeps_plain_names_and_does_not_follow_a_link(tmp_path):
    assert inside(tmp_path, "a", "b.pdf") == tmp_path.resolve() / "a" / "b.pdf"
    (tmp_path / "link").symlink_to("/etc/passwd")
    assert inside(tmp_path, "link").is_symlink()


def test_reports_stay_in_the_expenses_folder(tmp_path):
    with pytest.raises(ValueError):
        Expenses(tmp_path / "e.db").write_reports("..", tmp_path / "out")
    assert not (tmp_path / "out" / "expenses.csv").exists()


@pytest.mark.parametrize("url", [
    "http://169.254.169.254/latest/meta-data", "http://[fe80::1]:11434", "http://8.8.8.8", "http://[::ffff:8.8.8.8]",
    "http://user:pw@127.0.0.1", "http://127.0.0.1/?q=1", "http://127.0.0.1\n", "file:///etc/passwd"])
def test_only_nearby_model_servers_are_asked(url, monkeypatch):
    monkeypatch.setattr(lm._opener, "open", lambda *a, **k: pytest.fail("contacted"))
    with pytest.raises(ValueError):
        lm.list_local(url)


def test_a_public_name_is_not_asked(monkeypatch):
    answers = [(2, 1, 6, "", ("192.168.1.5", 80)), (2, 1, 6, "", ("93.184.216.34", 80))]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: answers)
    with pytest.raises(ValueError):
        lm.check_address("http://models.example")


@pytest.mark.parametrize("url", ["http://127.0.0.1:11434", "http://192.168.1.20:1234/v1", "http://100.101.1.2:11434/", "http://[::1]:11434"])
def test_nearby_addresses_are_accepted(url):
    assert lm.check_address(url) == url.rstrip("/")


def test_amounts_are_quick_on_long_rows_of_digits():
    start = time.perf_counter()
    for text in ("0" * 50_000, "-" + "0" * 50_000, "0" + " 000" * 15_000, "0" + ".000" * 15_000):
        parse_amount(text)
        amounts(text)
    assert time.perf_counter() - start < 2
    assert parse_amount("1.234.567,89") == 1234567.89 and parse_amount("-12.50") == -12.5
