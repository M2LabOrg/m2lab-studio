# Twin projects (owner-only)

Twin projects let the owner of a Studio hand the first drafts of a volunteer project
(a report, a website plan or a repository plan) to an agent, while every step that
matters stays with the owner. It is a LangGraph graph with an `interrupt()` at each
gate (`studio/m2lab/twin.py`).

```
draft ─► your review ─► (notes ─► revise ─► your review …)
             └─ approve (confirmed) ─► package for the client ─► client round
                                         └─ feedback ─► revise ─► your sign-off
your sign-off ─► approve (confirmed) ─► final package · or another client round
```

## Switch it on

It is off for everyone by default. On the computer that runs Studio:

```bash
export M2LAB_TWIN=1
export M2LAB_OWNER_NAME="Your name"   # shown on the review labels
```

The **Twin** page then appears for the owner only. A paired phone never sees it
(phones can only scan), and with the switch off every twin address answers 404.

## Safeguards

* **Nothing is sent for you.** The module has no e-mail, chat, upload or HTTP code
  (a test checks its imports). Approving makes a zip in `outbox/twin/<project>/packages/`
  for you to send yourself.
* **Two explicit confirmations.** A client package needs "I have read every file and
  approve" ticked; the final version needs a second confirmed sign-off.
* **AI labels you cannot edit away.** Every draft starts with "AI-generated draft, not yet
  reviewed"; packages say "AI-assisted, reviewed by <name> on <date>", with
  "provided as is, not professional advice". Each package holds `HOW-THIS-WAS-MADE.md`
  and `PRIVACY-NOTICE.md`.
* **Consent first.** A project starts only after you confirm the client knows AI helps,
  has the privacy notice, and the brief holds no personal data they have not agreed to share.
* **Audit log** of every decision, and **Delete** removes a project's working files.

## Drafting

The built-in drafter calls no model: it writes the standard outline for the pipeline
with the brief quoted, and your notes become open items. A model drafter can be passed
in (`Twin(settings, drafter=..., reviser=...)`) for the first paid dry run.
