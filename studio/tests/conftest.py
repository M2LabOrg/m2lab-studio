"""Shared fixtures: an isolated inbox/outbox and sample files, no network."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture()
def env(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith("M2LAB_") or k in {"OPENROUTER_API_KEY", "INDEXER_DB", "HOST", "CORS_ALLOWED_ORIGINS"}:
            monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("M2LAB_INBOX", str(tmp_path / "inbox"))
    monkeypatch.setenv("M2LAB_OUTBOX", str(tmp_path / "outbox"))
    monkeypatch.setenv("M2LAB_GRAPH_DB", str(tmp_path / "graph.db"))
    monkeypatch.setenv("INDEXER_DB", str(tmp_path / "kb" / "indexer.db"))
    monkeypatch.setenv("M2LAB_POLICY", str(tmp_path / "policy.yaml"))
    monkeypatch.setenv("M2LAB_LLM_PROVIDER", "none")
    (tmp_path / "inbox").mkdir()

    import m2lab.models as om

    def _no_network():
        raise OSError("tests never fetch the OpenRouter model list")

    monkeypatch.setattr(om, "_fetch", _no_network)

    import m2lab.spend as sp

    def _no_key_lookup(_key):
        raise OSError("tests never call OpenRouter")

    monkeypatch.setattr(sp, "_fetch_key_info", _no_key_lookup)
    sp._cache.clear()
    sp._month_cache.clear()
    return tmp_path


@pytest.fixture(scope="session")
def samples(tmp_path_factory) -> Path:
    from m2lab.samples import generate

    d = tmp_path_factory.mktemp("samples")
    generate(d)
    return d


class ScriptedModel:
    """Build a fake chat model that replays tool calls (no network)."""

    @staticmethod
    def make(responses):
        from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

        class _M(FakeMessagesListChatModel):
            def bind_tools(self, tools, **kwargs):  # tools are ignored: the script decides
                return self

            @property
            def _llm_type(self) -> str:
                return "scripted-fake"

        return _M(responses=responses)


def odt_table(rows: list[list[str]]) -> str:
    cells = ["".join(f"<table:table-cell><text:p>{c}</text:p></table:table-cell>" for c in r) for r in rows]
    return "<table:table>" + "".join(f"<table:table-row>{c}</table:table-row>" for c in cells) + "</table:table>"


def write_odt(path: Path, body: str, head: str = "") -> None:
    """An OpenDocument text file with this XML as its body."""
    import zipfile

    ns = "".join(f' xmlns:{n}="urn:oasis:names:tc:opendocument:xmlns:{u}:1.0"' for n, u in
                 (("office", "office"), ("text", "text"), ("table", "table"), ("draw", "drawing")))
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text", zipfile.ZIP_STORED)
        z.writestr("content.xml", f'<?xml version="1.0" encoding="UTF-8"?>{head}<office:document-content{ns}><office:body>'
                                  f"<office:text>{body}</office:text></office:body></office:document-content>")
