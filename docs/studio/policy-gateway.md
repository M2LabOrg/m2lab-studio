# Policy gateway

One local policy decides what may leave your computer. It applies to **every** AI
call: the inbox agent and its subagents, recipe drafting, forecast planning and *Ask*.
Edit it in **Studio → Settings → Privacy and safety policy**, or in
`m2lab-policy.yaml` (start from [`m2lab-policy.example.yaml`](../../m2lab-policy.example.yaml);
`M2LAB_POLICY` points to another path). With no file, safe defaults apply.

| Setting | Default | Effect |
|---|---|---|
| `mode` | `standard` | `local-only`: cloud providers are never called. `offline`: no AI at all. |
| `providers.allow/block` | all four allowed | Which providers may be used |
| `models.allow/block` | block `*:free` | Glob patterns on model ids |
| `openrouter.zdr` | `true` | Only zero-data-retention endpoints |
| `openrouter.data_collection` | `deny` | Never providers that store or train on prompts |
| `openrouter.only/ignore` | empty | Restrict provider slugs |
| `redaction.pii/secrets` | `true` | Replace personal data and secrets with `[REDACTED-…]` |
| `redaction.custom_patterns` | empty | Your own regular expressions |
| `limits.*` | 60 calls, 600k input tokens per file, 4096 output tokens per call | Budgets |
| `limits.monthly_budget_usd` | `0` (no cap) | Your monthly AI cap in dollars (Settings → Spending) |
| `limits.stop_at_monthly_cap` | `true` | Pause cloud AI calls once Studio's own count reaches the cap |
| `folders` | none | `local_only` or `block_llm` per path pattern |
| `audit.enabled` | `true` | One JSON line per call |
| `audit.log_content` | `false` | Prompt and answer text are never logged unless you turn this on |

Apps that read your projects through [`m2lab mcp`](claude-desktop.md) count as a cloud model here: the mode, folder
rules, redaction and audit log apply to them, and `mcp-app` in `providers.block` keeps them out.

The OpenRouter settings are sent as OpenRouter's
[provider routing](https://openrouter.ai/docs/features/provider-routing) object, so
OpenRouter enforces them as well.

Redaction uses the patterns of the Guardrail MCP server (one source of truth), plus
your own. It works on text; images sent to a vision model (off by default) are not
redacted.

What it looks for: email addresses, phone numbers (international and UK), UK postcodes,
National Insurance and NHS numbers, card numbers and secrets anywhere in the text. A
person's name, address or birth date looks like any other words, so it is hidden only
where something says what it is: a table column called "First name" or "Date of birth", a
"Name" column beside email addresses, or a form line such as "Surname: Silva". A name in
the middle of a sentence is not recognised. You still see every value on your own
computer; only the text for the cloud model changes.

The audit log is `outbox/.state/llm-audit.jsonl` (file mode 600) and is shown in
**Settings → Audit log**: time, purpose, provider, model, characters sent, what was
hidden, tokens, approximate cost, and whether the call was blocked.

## Monthly spend and cap

The small ring at the bottom of the sidebar fills as this month's AI spend nears
your cap, and Studio shows a short notice at 50%, 75% and 100%. It is there while the
model in Settings can cost money, and gone with a local model, no AI, or a policy that
keeps calls on this computer. Click it, or open
**Settings → Spending**, to see the numbers and set a cap. All figures are
approximate.

- **What Studio counts.** Each audit line carries `cost_usd`: OpenRouter's own
  figure for that call when its answer includes one, otherwise an estimate from the
  public model prices and the token counts. Local models cost nothing.
- **What OpenRouter says.** With an OpenRouter key, Studio asks
  `GET https://openrouter.ai/api/v1/key` for this month's use and the key's own
  limit (for example 4 USD a month). This request sends only the key, as a bearer
  header, and no Studio data. The key is never logged or shown. OpenRouter's figure
  covers every app that uses the same key. Answers are reused for two minutes.
- **Which cap.** The cap set in Settings wins. With none, the key's monthly limit
  at OpenRouter is used, if it has one.
- **When OpenRouter can't be reached** (offline, a refused key), or the policy mode
  is `local-only` or `offline`, Studio shows its own count instead and says so.
- **At the cap.** With *Pause AI calls when the cap is reached* on, Studio stops
  cloud calls once its own count reaches the cap, and the audit log records the
  blocked call. OpenRouter also enforces the key's own limit on its side.
