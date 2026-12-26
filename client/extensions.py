"""Extensions: optional Python packages that add owner-only pages to Studio.

An extension is switched on by the person who runs Studio, by naming its module in
``M2LAB_EXTENSIONS`` (comma-separated). Nothing is discovered automatically. Each module
provides ``register(studio)`` and uses the :class:`Studio` handle it is given to:

* ``studio.blueprint(bp)``: add Flask routes. Studio's own access checks (host names,
  other websites, pairing, the ``X-M2Lab`` header on writes) run before every request,
  and a paired phone can never reach them (phones may only scan).
* ``studio.owner_only()``: call it in each route; it answers 403 for anyone but the owner.
* ``studio.page(route, label, script, style=None)``: a page in the menu, shown to the
  owner only. ``script`` and ``style`` are served from the extension's own ``static``
  folder at ``/ext/<name>/...``.

In the browser the extension's script adds its view with::

    (window.M2LabExt = window.M2LabExt || []).push((studio) => {
      studio.registerView("twin", (route) => { studio.main.innerHTML = "..."; });
      studio.registerSettings("twin", "Twin", (box) => { box.textContent = "..."; });  // a section in Settings
    });

An extension can also add another way to reach a model: see ``m2lab/connections.py``.

Stdlib + Flask only.
"""

from __future__ import annotations

import importlib
import logging
import os
import re
from pathlib import Path

from flask import Blueprint

log = logging.getLogger("m2lab.extensions")
_NAME = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")
_ROUTE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
_ASSET = re.compile(r"^[\w.-]{1,80}\.(js|css)$")
RESERVED = {"inbox", "job", "scan", "expenses", "ask", "graph", "recipes", "settings", "projects"}

PAGES: list[dict] = []    # {"route", "label", "script", "style"}: what the browser is told about
LOADED: list[str] = []


class Studio:
    """The handle an extension gets: the only parts of Studio it should rely on."""

    def __init__(self, app, name: str, static_dir: Path | None, owner_only, settings):
        self._app, self.name, self._static = app, name, static_dir
        self.owner_only = owner_only
        self.settings = settings

    def blueprint(self, bp: Blueprint) -> None:
        self._app.register_blueprint(bp)

    def page(self, route: str, label: str, script: str, style: str | None = None) -> None:
        if not _ROUTE.match(route) or route in RESERVED or any(p["route"] == route for p in PAGES):
            raise ValueError(f"extension {self.name}: route {route!r} is not allowed or already used")
        for asset in filter(None, (script, style)):
            if not _ASSET.match(asset) or not self._static or not (self._static / asset).is_file():
                raise ValueError(f"extension {self.name}: {asset!r} is not in its static folder")
        PAGES.append({"route": route, "label": str(label)[:30], "script": f"/ext/{self.name}/{script}",
                      "style": f"/ext/{self.name}/{style}" if style else None})


def names() -> list[str]:
    raw = [n.strip() for n in os.environ.get("M2LAB_EXTENSIONS", "").split(",") if n.strip()]
    return [n for n in raw if _NAME.match(n)]


def load(app, owner_only, settings) -> list[str]:
    """Import and register each named extension. One that fails is logged and skipped."""
    for name in names():
        if name in LOADED:
            continue
        try:
            mod = importlib.import_module(name)
            static = Path(mod.__file__).resolve().parent / "static"
            if static.is_dir():
                app.register_blueprint(Blueprint(f"ext_{name}", name, static_folder=str(static),
                                                 static_url_path=f"/ext/{name}"))
            mod.register(Studio(app, name, static if static.is_dir() else None, owner_only, settings))
            LOADED.append(name)
            log.info("Extension loaded: %s", name)
        except Exception as exc:  # never stop Studio from starting
            log.error("Extension %s was not loaded: %s", name, exc)
    return LOADED


def pages() -> list[dict]:
    return list(PAGES)
