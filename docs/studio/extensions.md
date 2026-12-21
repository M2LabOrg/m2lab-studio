# Extensions

Studio can load optional Python packages that add owner-only pages. Nothing loads
unless you name the package in `M2LAB_EXTENSIONS` on the computer that runs Studio:

```bash
pip install -e ../my-extension
export M2LAB_EXTENSIONS=my_extension
```

An extension's module defines `register(studio)` and uses the handle it gets
(see `client/extensions.py`):

| Call | What it does |
|---|---|
| `studio.blueprint(bp)` | Adds Flask routes. Studio's access checks run first on every request (host names, other websites, pairing, the `X-M2Lab` header on writes). Paired phones can only scan, so they never reach these routes. |
| `studio.owner_only()` | Call it in each route: 403 for anyone but the owner. |
| `studio.page(route, label, script, style=None)` | A menu entry for the owner, with a script (and optional stylesheet) from the package's `static/` folder, served at `/ext/<name>/`. Studio's own routes cannot be taken. |
| `studio.settings()` | Studio's settings (paths such as the outbox). |

In the browser, the script registers its view before Studio draws the page:

```js
(window.M2LabExt = window.M2LabExt || []).push((studio) => {
  studio.registerView("my-page", (route) => { studio.main.innerHTML = "<h1>Hello</h1>"; });
});
```

The handle also gives `api`, `h` (escape), `md`, `toast`, `ago`, `$`, `$$` and `main`.
The page keeps Studio's strict content policy: no inline scripts, styles or handlers.

An extension that fails to load is logged and skipped; Studio still starts.
