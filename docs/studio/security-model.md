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
- Heuristics flag instruction-like text (English, plus common French, German, Spanish and Portuguese
  phrasings); such files are held for human review and get a security finding. This holds in
  every recipe, including ones without an approval step (unless review is switched off).
- `studio/tests/test_prompt_injection.py` hides attacks in PDF (white text), Excel, Word, ODT
  tables, CSV, text and JSON files, checks that ordinary manual wording is not flagged, and
  plays a model that obeys the attack to check that the agent still cannot leave its folder,
  read system files or change its playbooks.
- Lessons from your edits (Settings) can quote issue titles written from file text, so they
  are untrusted too: they reach the reviewer only inside `<user_lessons untrusted="true">`,
  after redaction, a lesson with instruction-like text is never sent, and there are at most
  12 lessons per file. They stay in `outbox/.state/lessons.json` on your computer.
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
  repository, never sent back to the browser, and are scrubbed from logs and the audit
  file.
- MCP servers are started with a minimal environment that does not include API keys. The
  document server checks every path it is asked to read or write, and the agent can point
  it only at the files of its own job.
- `local-only` means the model runs on this computer or its own network. An Ollama cloud
  model, or an Ollama server on the internet, does not count.
- Reports quote your files as plain text: HTML and picture links from a file are not kept
  active, and text in Excel and CSV files cannot start a formula.

**Web app**
- Listens on `127.0.0.1` by default; Docker publishes the port on localhost only.
- Debug mode is off by default; the Flask secret key is random unless you set one.
- The app is the Studio only. The older classic chat (folder browser, script runner,
  software installers, web scraping UI) was removed, and `/` opens the Studio.
- Studio API: state-changing requests need an `X-M2Lab: 1` header (a cross-site page
  cannot send it), strict Content Security Policy, no inline scripts, frame and sniffing
  protection, downloads limited to known result files in the job's own folder.
- Writes from another website are refused: a request whose `Origin` or `Sec-Fetch-Site`
  shows it came from another site gets a 403, so a web page cannot change anything here.
- Another website cannot use the API to read either: only a link that you click is let
  through, and the page it came from cannot see what it opens.
- Every request that does not come from this computer needs pairing
  ([phone-access.md](phone-access.md)). A request that a proxy passes on (Tailscale Serve,
  nginx, a tunnel) counts as another device, so open `/pair?code=` with the owner code
  once there. Wrong codes are rate limited. The app does not start without these checks.
- DNS rebinding is blocked: requests must name `localhost`, an IP address, this computer's
  own `.local` name, or a host you list in `M2LAB_ALLOWED_HOSTS`.
- Every kind of request has a size limit, and Flask's debug mode is ignored while other
  devices can reach the app.
- A backup cannot bring in pairing codes, paired phones or hidden files when you restore it.
- In Docker the container drops the system rights it does not use.
- A saved API key is only used with the provider and server it was entered for. The
  OpenRouter key stays saved while a local model is in use, is only ever sent to
  OpenRouter, and is removed only with *Delete saved key* in Settings. The key of any
  other server is forgotten when its address changes.

**The repository**
- `main` is protected: changes arrive only through pull requests, which need the
  maintainer's approval as code owner. Force pushes and deleting `main` are blocked.
- Nothing merges automatically: Dependabot opens pull requests, and a person merges them.
  GitHub Actions cannot approve pull requests, workflows get a read-only token, only
  actions by GitHub or verified creators may run, and workflows from outside
  contributors wait for approval.
- Secret scanning with push protection, Dependabot alerts and CodeQL are on. Report a
  vulnerability privately through the repository's Security tab ([SECURITY.md](../../SECURITY.md)).

## Limits (please read)

- Redaction is pattern-based. It catches common personal data and secret formats, not
  everything: names, addresses and birth dates are hidden in labelled table columns and
  form lines, and are not recognised in the middle of a sentence. Use
  `local-only` mode or folder rules for truly sensitive files.
- Images sent to a vision model (off by default) are not redacted.
- Prompt-injection detection is heuristic. The design limits what a manipulated agent can
  do, and a human approves; it does not make injection impossible.
- There are no user accounts. A paired phone is a scanner: it can send in pages and
  receipts, and cannot read results, ask questions, approve or change settings. Only
  this computer (or a browser paired with the separate owner code) has full access.
  Pair only your own devices, keep the app on localhost or a trusted network, and delete
  the pairing code to revoke phones.

M2Lab Studio is free software provided "as is", without warranty. You use it at your
own risk and are responsible for the data you send to third-party AI providers.
