# Privacy

M2Lab Studio runs on your own computer. **M2Lab collects nothing**: there is no
account, no analytics, no telemetry, and no server of ours that your files or
usage pass through. You are in control of your data.

## What leaves your computer, and when

Only what you choose to send:

- **Cloud AI models (OpenRouter by default).** When a job or a question uses a
  cloud model, the text of the files involved goes to that provider. Before it
  does, Studio hides personal data and secrets it can detect (you can add your
  own patterns), and OpenRouter routing is limited to zero-data-retention
  providers that don't train on your data. Detection is never perfect, so don't
  send anything you would not want a provider to see. The provider's own terms
  and privacy policy apply.
- **A local model, or no-AI mode, keeps everything on your machine.** Choose this
  in Settings, or per folder, for sensitive files.
- **Model lists and optional model downloads.** Studio asks OpenRouter for its
  list of models, and the optional forecasting foundation models are downloaded
  from Hugging Face the first time you use them. These requests carry none of
  your files.
- **Spend check.** With an OpenRouter key, Studio asks OpenRouter how much the
  key has used this month and what its limit is, so it can show the spend ring.
  The request carries only the key and none of your files.

## What stays on your computer

Your inbox and outbox folders, reports, the knowledge base and graph, settings,
pairing codes, the audit log and your lessons. The audit log records where each AI call went,
its cost and what was hidden, never the content. Delete these folders to remove
everything.

## Lessons from your edits

When you dismiss or change an issue, Studio keeps a short lesson (for example
"You dismissed 'Garbled text' issues on technical document PDFs") so its
reviewer stops repeating it. Lessons can quote text from your documents, so they
stay in your outbox on this computer and are only read by your own agent. They
are never shared with M2Lab or anyone else. When a lesson goes to a cloud model
as part of a review, it passes the same privacy gateway as your files. In
Settings you can see and delete each lesson, or turn off "Learn from my edits".

## Phone access

Off by default. When you pair a phone, it talks only to your computer over your
local network, and it can only scan documents.

## Twin projects (owner-only, off by default)

Only if you set `M2LAB_TWIN=1`, and only for your own access level. Client briefs,
drafts, notes and packages stay in `outbox/twin/` on your computer. Studio never
e-mails, uploads or publishes them: approving makes a zip for you to send yourself.
Every file says it was made with AI and whether you reviewed it, and each package
carries a privacy notice for the client. Deleting a project removes its files and
saved run.

## Who is responsible for what

If you use Studio to process other people's personal data (for example, at
work), you decide what is processed and which AI provider sees it, so the data
protection duties for that processing (such as GDPR) are yours or your
organisation's.

Questions: see [SECURITY.md](SECURITY.md) for how to contact the maintainer.
