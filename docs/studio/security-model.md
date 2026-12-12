# Security model

M2Lab Studio processes files you did not write (supplier PDFs, emails, drawings from
anyone) with an AI agent. This page says what it protects against, how, and what it
does not do. Report problems as described in [SECURITY.md](../../SECURITY.md).

## What we assume

- The computer running the Studio, and the people who use it, are trusted.
- **Every dropped file is untrusted**: it may be malformed, huge, a symlink, or contain
  text written to manipulate an AI ("ignore your instructions and…").
- AI providers are outside your control: send them as little as possible.
- AI output can be wrong or manipulated, so it is checked and cited, and a person
  approves before anything important is published.

## Protections

**Files**
- Only regular files inside the inbox are read: symlinks are skipped, paths are
  resolved and must stay inside the inbox, folders are walked without following links.
- Type allow-list by extension, size limit per file (`M2LAB_MAX_FILE_MB`, default 100),
  file count limit per drop, image pixel limit, archives are never unpacked.
- Files are only parsed, never executed. Spreadsheet cells that look like formulas are
  neutralised in the Excel export.
- Uploads from the web UI get safe names, are checked, written to a staging folder and
  moved into the inbox only when complete.

**Prompt injection**
- File text reaches the model only inside `<file_content untrusted="true">` blocks, with
  instructions to treat it as data.
- Heuristics flag instruction-like text; such files are held for human review and get a
  security finding.
- The agent's tools are least-privilege: it can read the job's extracted content and
  record results. It has no shell (`execute` and `delete` are removed), cannot write its
  own playbooks, and works in a per-job virtual folder. Findings must cite evidence ids
  that exist, so invented claims are rejected.
- Nothing is published to the knowledge base or graph before approval when a review is
  needed; a rejection publishes nothing.

**Data leaving the computer**: the [policy gateway](policy-gateway.md) checks every call,
redacts personal data and secrets, enforces budgets, asks OpenRouter for zero data
retention and no training, and writes an audit log without content.

**Secrets**
- API keys come from `.env`, environment variables, or the first-run screen, which saves
  them to `outbox/.state/settings.json` with file mode 600. They are never written to the
  repository, never sent back to the browser (the classic chat's `/api/config` now masks
  them too), and are scrubbed from logs and the audit file.
- MCP servers are started with a minimal environment that does not include API keys.

**Web app**
- Listens on `127.0.0.1` by default; Docker publishes the port on localhost only.
- Debug mode is off by default; the Flask secret key is random unless you set one;
  websockets are same-origin.
- Studio API: state-changing requests need an `X-M2Lab: 1` header (a cross-site page
  cannot send it), strict Content Security Policy, no inline scripts, frame and sniffing
  protection, downloads limited to known result files in the job's own folder.
- Writes from another website are refused for the whole app, classic chat included: a
  request whose `Origin` or `Sec-Fetch-Site` shows it came from another site gets a 403,
  so a web page cannot make the app install software, run code or change settings.
- Whenever other devices can reach the app (phone access on, or `BIND_ADDRESS` / `HOST`
  beyond 127.0.0.1), every non-local request needs the pairing code, including the
  classic chat and its websocket ([phone-access.md](phone-access.md)). Wrong codes are
  rate limited. If the Studio cannot load, the classic chat refuses other devices.
- DNS rebinding is blocked: requests must name `localhost`, an IP address, a `*.local`
  name, or a host you list in `M2LAB_ALLOWED_HOSTS`.
- A saved API key is only used with the provider and server it was entered for:
  switching provider or server address without entering a key forgets it.

## Limits (please read)

- Redaction is pattern-based. It catches common personal data and secret formats, not
  everything (names, addresses and free text are not reliably detected). Use
  `local-only` mode or folder rules for truly sensitive files.
- Images sent to a vision model (off by default) are not redacted.
- Prompt-injection detection is heuristic. The design limits what a manipulated agent can
  do, and a human approves; it does not make injection impossible.
- There are no user accounts: a paired device can do everything this computer can,
  including changing settings and, in the classic chat, running scripts. Pair only your
  own devices, keep the app on localhost or a trusted network, and delete the pairing
  code to revoke them.
- The classic chat (`/`) is older code with a wider feature set (folder access, scripts,
  web scraping); the hardening above applies to its LLM calls, binding and key handling.

M2Lab Studio is free software provided "as is", without warranty. You use it at your
own risk and are responsible for the data you send to third-party AI providers.
