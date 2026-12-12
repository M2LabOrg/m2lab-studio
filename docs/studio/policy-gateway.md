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
| `folders` | none | `local_only` or `block_llm` per path pattern |
| `audit.enabled` | `true` | One JSON line per call |
| `audit.log_content` | `false` | Prompt and answer text are never logged unless you turn this on |

The OpenRouter settings are sent as OpenRouter's
[provider routing](https://openrouter.ai/docs/features/provider-routing) object, so
OpenRouter enforces them as well.

Redaction uses the patterns of the Guardrail MCP server (one source of truth), plus
your own. It works on text; images sent to a vision model (off by default) are not
redacted.

The audit log is `outbox/.state/llm-audit.jsonl` (file mode 600) and is shown in
**Settings → Audit log**: time, purpose, provider, model, characters sent, what was
hidden, tokens, and whether the call was blocked.
