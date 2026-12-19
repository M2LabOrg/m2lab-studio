"""Settings with sensible defaults. Nothing needs a config file.

Resolution order (first wins):
  1. Environment variables (``OPENROUTER_API_KEY``, ``M2LAB_MODEL`` ...)
  2. ``<outbox>/.state/settings.json``, written by the first-run setup in the UI
  3. Built-in defaults

The settings file holds the user's API key, so it is created with 0600
permissions, lives in the git-ignored outbox, and the key is never returned to
the browser or written to logs (see :func:`mask_secret`).

Stdlib only: imported by the Flask app.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

# One place for the product name, so a rename is a one-line change.
PRODUCT_NAME = os.environ.get("M2LAB_PRODUCT_NAME", "M2Lab Studio")

DEFAULT_OPENROUTER_MODEL = "anthropic/claude-sonnet-4.5"
DEFAULT_OLLAMA_MODEL = "qwen3:8b"
PROVIDERS = ("openrouter", "ollama", "openai-compatible", "none")

# Files the inbox accepts. Anything else is recorded as "skipped" with a reason.
ALLOWED_EXTENSIONS = {
    # drawings and CAD
    ".pdf", ".dxf",
    # images (scans, photos of drawings, screenshots)
    ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp",
    # office
    ".xlsx", ".xlsm", ".csv", ".tsv", ".docx",
    # text-like
    ".txt", ".md", ".json", ".xml", ".yaml", ".yml", ".ini", ".cfg", ".log",
    ".step", ".stp", ".iges", ".igs",
}

_SECRET_RE = re.compile(r"(sk-or-v1-[A-Za-z0-9]{8,}|sk-[A-Za-z0-9_\-]{16,})")


def mask_secret(value: str | None) -> str:
    """Return a display-safe version of a secret: ``sk-or-…a1b2``."""
    if not value:
        return ""
    value = str(value)
    if len(value) <= 8:
        return "••••"
    return f"{value[:6]}…{value[-4:]}"


def scrub(text: str) -> str:
    """Remove anything that looks like an API key from text bound for logs."""
    return _SECRET_RE.sub("[REDACTED-KEY]", text or "")


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    inbox: Path = field(default_factory=lambda: REPO_ROOT / "inbox")
    outbox: Path = field(default_factory=lambda: REPO_ROOT / "outbox")

    provider: str = "none"  # openrouter | ollama | openai-compatible | none (offline)
    model: str = ""
    vision_model: str = ""  # the "eyes": looks at page pictures; empty = the thinking model does it
    fallback_models: list = field(default_factory=list)  # tried in order when the main model does not answer; off when empty
    agent_mode: str = "single"  # how the review is split between agents: single | parallel | swarm (see agent.py)
    api_key: str = ""
    base_url: str = ""

    hitl: str = "auto"  # off | auto | always
    redact: bool = True
    vision: bool = True
    learn: bool = True  # "Learn from my edits": keep local lessons from dismissals and edits
    max_file_mb: int = 100
    max_files_per_job: int = 25
    max_agent_steps: int = 60
    kb_session: str = "m2lab-inbox"
    indexer_db: Path = field(default_factory=lambda: REPO_ROOT / "client" / "kb_data" / "indexer.db")
    graph_db: Path = field(default_factory=lambda: REPO_ROOT / "client" / "kb_data" / "graph.db")
    mcp_launch: str = "auto"  # auto | python | uv
    use_document_mcp: bool = False

    # ── derived paths ────────────────────────────────────────────────────────
    @property
    def state_dir(self) -> Path:
        return self.outbox / ".state"

    @property
    def ledger_db(self) -> Path:
        return self.state_dir / "ledger.db"

    @property
    def expenses_db(self) -> Path:
        return self.state_dir / "expenses.db"

    @property
    def checkpoint_db(self) -> Path:
        return self.state_dir / "checkpoints.db"

    @property
    def settings_file(self) -> Path:
        return self.state_dir / "settings.json"

    @property
    def agent_enabled(self) -> bool:
        if self.provider == "openrouter":
            return bool(self.api_key)
        if self.provider in {"ollama", "openai-compatible"}:
            return bool(self.base_url and self.model)
        return False

    def describe_model(self) -> str:
        if not self.agent_enabled:
            return "Offline mode (no model connected)"
        label = {"openrouter": "OpenRouter", "ollama": "Ollama", "openai-compatible": "OpenAI-compatible"}
        eyes = f" · eyes: {self.vision_model}" if self.vision_model and self.vision_model != self.model else ""
        how = {"parallel": " · parallel subagents", "swarm": " · swarm"}.get(self.agent_mode, "")
        return f"{label.get(self.provider, self.provider)} · {self.model}{eyes}{how}"

    def public_dict(self) -> dict:
        """Settings safe to show in the UI: the key is masked."""
        d = asdict(self)
        d["api_key"] = mask_secret(self.api_key)
        d["has_api_key"] = bool(self.api_key)
        for k, v in list(d.items()):
            if isinstance(v, Path):
                d[k] = str(v)
        # In Docker the inbox path is inside the container: show the host folder instead
        d["inbox_label"] = os.environ.get("M2LAB_INBOX_LABEL", "")
        d["agent_enabled"] = self.agent_enabled
        d["model_label"] = self.describe_model()
        return d


_SETTINGS_CACHE: dict[str, tuple[tuple, dict]] = {}


def _read_file_settings(outbox: Path) -> dict:
    """The saved setup. Re-read only when the file changes; callers get their own copy."""
    path = outbox / ".state" / "settings.json"
    try:
        st = path.stat()
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    hit = _SETTINGS_CACHE.get(str(path))
    if hit and hit[0] == stamp:
        return dict(hit[1])
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        return {}
    if not isinstance(data, dict):
        return {}
    _SETTINGS_CACHE[str(path)] = (stamp, data)
    return dict(data)


def load_settings(**overrides) -> Settings:
    """Build settings from env, the setup file and defaults."""
    try:  # load the repo .env if python-dotenv is around; never required
        from dotenv import load_dotenv

        load_dotenv(REPO_ROOT / ".env", override=False)
    except Exception:
        pass

    s = Settings()
    if os.environ.get("M2LAB_INBOX"):
        s.inbox = Path(os.environ["M2LAB_INBOX"]).expanduser()
    if os.environ.get("M2LAB_OUTBOX"):
        s.outbox = Path(os.environ["M2LAB_OUTBOX"]).expanduser()
    if "outbox" in overrides and overrides["outbox"]:
        s.outbox = Path(overrides["outbox"]).expanduser()
    if "inbox" in overrides and overrides["inbox"]:
        s.inbox = Path(overrides["inbox"]).expanduser()

    saved = _read_file_settings(s.outbox)
    if saved.get("inbox") and not os.environ.get("M2LAB_INBOX") and not overrides.get("inbox"):
        s.inbox = Path(saved["inbox"]).expanduser()

    # Provider: env beats saved setup; an OpenRouter key alone selects OpenRouter.
    env_provider = os.environ.get("M2LAB_LLM_PROVIDER", "").strip().lower()
    env_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if env_provider:
        s.provider = env_provider
    elif env_key:
        s.provider = "openrouter"
    else:
        s.provider = saved.get("provider", "none")

    if s.provider == "openrouter":
        s.api_key = env_key or saved.get("api_key", "")
        s.model = os.environ.get("M2LAB_MODEL") or saved.get("model") or DEFAULT_OPENROUTER_MODEL
        s.base_url = "https://openrouter.ai/api/v1"
    elif s.provider == "ollama":
        s.base_url = (os.environ.get("M2LAB_LLM_BASE_URL") or saved.get("base_url")
                      or os.environ.get("OLLAMA_HOST", "http://localhost:11434"))
        s.model = os.environ.get("M2LAB_MODEL") or saved.get("model") or DEFAULT_OLLAMA_MODEL
        s.api_key = "ollama"
    elif s.provider == "openai-compatible":
        s.base_url = os.environ.get("M2LAB_LLM_BASE_URL") or saved.get("base_url", "")
        s.model = os.environ.get("M2LAB_MODEL") or saved.get("model", "")
        s.api_key = os.environ.get("M2LAB_LLM_API_KEY") or saved.get("api_key", "")
    else:
        s.provider = "none"
    if s.provider != "none":
        s.vision_model = (os.environ.get("M2LAB_VISION_MODEL") or saved.get("vision_model") or "").strip()
    if s.provider == "openrouter":
        env_fb = os.environ.get("M2LAB_FALLBACK_MODELS")
        fb = env_fb.split(",") if env_fb is not None else saved.get("fallback_models") or []
        s.fallback_models = [m.strip() for m in fb if isinstance(m, str) and m.strip() and m.strip() != s.model][:3]

    mode = (os.environ.get("M2LAB_AGENT_MODE") or saved.get("agent_mode") or "single").strip().lower()
    s.agent_mode = mode if mode in {"single", "parallel", "swarm"} else "single"

    s.hitl = (os.environ.get("M2LAB_HITL") or saved.get("hitl") or "auto").lower()
    if s.hitl not in {"off", "auto", "always"}:
        s.hitl = "auto"
    s.redact = _env_bool("M2LAB_REDACT", saved.get("redact", True))
    s.vision = _env_bool("M2LAB_VISION", saved.get("vision", True))
    s.learn = _env_bool("M2LAB_LEARN", saved.get("learn", True))
    s.max_file_mb = int(os.environ.get("M2LAB_MAX_FILE_MB", s.max_file_mb))
    s.max_agent_steps = int(os.environ.get("M2LAB_MAX_AGENT_STEPS", s.max_agent_steps))
    s.kb_session = os.environ.get("M2LAB_KB_SESSION", s.kb_session)
    if os.environ.get("INDEXER_DB"):
        s.indexer_db = Path(os.environ["INDEXER_DB"])
    if os.environ.get("M2LAB_GRAPH_DB"):
        s.graph_db = Path(os.environ["M2LAB_GRAPH_DB"])
    s.mcp_launch = os.environ.get("M2LAB_MCP_LAUNCH", s.mcp_launch)
    s.use_document_mcp = _env_bool("M2LAB_DOCUMENT_MCP", s.use_document_mcp)

    for k, v in overrides.items():
        if v is not None and hasattr(s, k) and k not in {"inbox", "outbox"}:
            setattr(s, k, v)
    return s


def save_setup(outbox: Path, data: dict) -> None:
    """Persist first-run setup choices (owner-only permissions, atomic write)."""
    allowed = {"provider", "model", "vision_model", "fallback_models", "agent_mode", "api_key", "base_url", "inbox", "hitl", "redact", "vision", "learn"}
    state = outbox / ".state"
    state.mkdir(parents=True, exist_ok=True)
    current = _read_file_settings(outbox)
    # A saved key only ever goes to the server it was entered for: if the provider or
    # server address changes and no new key is given, forget the old key.
    if not data.get("api_key") and current.get("api_key") and (
            ("provider" in data and data["provider"] != current.get("provider"))
            or ("base_url" in data and (data["base_url"] or "") != (current.get("base_url") or ""))):
        current.pop("api_key", None)
    for k, v in data.items():
        if k not in allowed:
            continue
        if k == "api_key" and not v:
            continue  # empty means "keep the saved key"
        current[k] = v
    if current.get("provider") not in PROVIDERS:
        current["provider"] = "none"
    fd, tmp = tempfile.mkstemp(dir=state, prefix=".settings-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump(current, fh, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, state / "settings.json")
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
