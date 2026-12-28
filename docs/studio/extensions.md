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
  // optional: a section of its own in Settings, below Model. #/settings?open=my-page goes to it
  studio.registerSettings("my-page", "My page", (box) => { box.innerHTML = "<div class='card'>Hello</div>"; });
  // optional: a line about a project, on its page and beside its chats. Leave the box empty to show nothing
  // (and registerProjectOption(label, hint, async (project) => {}) adds a tick box to the New project window)
  studio.registerProject((box, project) => { box.textContent = `A note about ${project.name}`; });
});
```

The handle also gives `api`, `h` (escape), `md`, `toast`, `ago`, `$`, `$$`, `main` and `modelName`.
The page keeps Studio's strict content policy: no inline scripts, styles or handlers.

## Another way to reach a model

An extension can also add a connection to a model that Studio does not know. `m2lab.connections.add(...)` takes an object
that says which work it does ("ask" for questions about files, "review" for files in the inbox) and builds the model.
See `studio/m2lab/connections.py` for its parts. If it keeps count of its own spending, the ring in the menu shows that too, beside
Studio's own; after a change, its page can call `studio.refreshSpend()`. Its calls pass the same gateway as every other call: folder rules,
redaction, the budget and the audit log. Nothing uses a connection unless the extension offers it and the person chose it.

An extension that fails to load is logged and skipped; Studio still starts.
