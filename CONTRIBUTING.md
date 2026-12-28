# Contributing to M2Lab Studio

Thank you for your interest in contributing to M2Lab Studio. This document outlines the process for reporting issues and submitting improvements.

## Getting Started

1. Fork the repository and clone it locally.
2. Follow the quickstart in the README to get Studio running (`make demo-local` works without Docker).
3. Create a branch for your change: `git checkout -b feature/your-change`.

## Project Structure

```
studio/            M2Lab Studio: LangGraph pipeline, Deep Agents agent, tests
client/            Studio web app (Flask)
servers/           MCP servers (each with an mcp_project/ subdirectory)
docs/              Architecture and integration guides
```

Each MCP server is independently runnable. You only need to set up the server(s) relevant to your change.

## Running a Server

```bash
cd servers/<name>/mcp_project
uv sync
uv run <server_name>.py
```

## Your first contribution

Look for issues labelled **good first issue**. Each one says what to change, where the code is and how to check it.
Comment on the issue before you start, so two people don't do the same work. No issue fits? A clearer sentence in the
docs, or a small file that Studio reads wrongly (with nothing private in it), is just as useful.

Everyone taking part agrees to the [Code of Conduct](CODE_OF_CONDUCT.md).

## Running the Studio

```bash
pip install -e "./studio[dev]" -r client/requirements.txt
m2lab studio
# Opens at http://localhost:5001/studio
```

## Running the Tests

```bash
pip install -e "./studio[dev]" -r client/requirements.txt
make test
```

With uv, `cd studio && uv sync && uv run pytest` runs the agent tests too: the `dev` group (pytest,
reportlab and statsforecast) is installed by default. The web app tests skip themselves until
`client/requirements.txt` is installed, so use the pip line above for the full suite. The tests need no
network and no API key. The **Tests** workflow
runs them on Python 3.11 and 3.13 for every pull request.

The same workflow also opens every page in a real browser at phone, window and desktop widths, approves a
sample file, and fails on page errors or cut-off text. To run that part yourself:

```bash
pip install playwright && playwright install chromium
cd studio && python -m pytest tests/browser
```

Without Playwright those tests skip themselves.

## Making Changes

- **Bug fixes and small improvements** — open a PR directly.
- **New MCP servers or significant features** — open an issue first to discuss the design.
- **Breaking changes** — please flag these clearly in the PR description.

## Never commit your data

Running the app writes your own data into the repository folder: the search index in
`client/kb_data/`, and processed files, settings and the audit log in `inbox/` and `outbox/`. These hold text
from the files you indexed, so they must never be committed. They are git-ignored, and two checks back that up:

- `make hooks` (run by `make setup`, `make demo` and `make demo-local`) turns on a pre-commit hook that refuses databases,
  `sessions.json`, uploads, inbox/outbox, logs, `.env`, keys and files over 2 MB.
- The **No personal data** workflow runs the same check (`make check-data`) on every pull request.

Never use `git add -f` on these paths, and review `git status` before committing. If a file really must be
committed, add its path to `.data-allowlist` and say why in the pull request.

## How changes get in

`main` is protected. Open a pull request from your fork or branch; it is merged once the maintainer
has reviewed and approved it. Nothing is merged automatically, Dependabot updates included.

## Code Style

- Python: follow PEP 8; use `uv` for dependency management.
- MCP servers: use [FastMCP](https://github.com/jlowin/fastmcp) (`mcp >= 1.27, < 2`).
- Commit messages: short imperative summary (`add`, `fix`, `update`), not past tense.

## Licence

By submitting a pull request you agree that your contribution will be licensed under the [Apache 2.0 licence](LICENSE).

## Questions

Open an issue and choose **Question**. We are happy to help.
