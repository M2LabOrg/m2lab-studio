# Proposal: a fresher, cheaper default model pair

Status: **proposal only.** The default is still `anthropic/claude-sonnet-4.5` (`studio/m2lab/settings.py`) and
the eyes default in the setup screen is `deepseek/deepseek-v4.1-flash`. Nothing switches until Michel approves.

**Update, 22 Dec 2026:** the setup screen now offers two ready-made choices, *Everyday* (`deepseek/deepseek-v4.1-flash`
for text and pictures) and *Careful* (`deepseek/deepseek-v4-pro-0813` with V4.1 Flash for pictures), and a first-time
setup starts on Everyday. The code default used when only an API key is set in `.env` has not changed.

## Recommendation

| Role | Model | Price per 1M tokens (in / out) | Why |
|---|---|---|---|
| Thinking | `deepseek/deepseek-v4-pro` | $0.90 / $1.50 | Strong tool use and long context (1M), about a fifth of today's cost. Text only. |
| Eyes | `deepseek/deepseek-v4.1-flash-1214` | $0.034 / $0.46 | Released 14 Dec 2026; reads images; a near-free look at each page picture. |

Keep `anthropic/claude-sonnet-5.5` (with `google/gemini-3.8-flash` as eyes) as the suggested **premium** choice in
the picker, for people who want the most careful reviews.

## Estimated cost per file

From `python -m m2lab.model_costs` with a typical drawing or BOM file (agent run about 60k tokens in and 6k out,
four page pictures for the eyes):

| Pair | Per file | Per 100 files |
|---|---|---|
| Today: Claude Sonnet 4.5 for both | $0.35 | $34.80 |
| **Proposed: DeepSeek V4 Pro + V4.1 Flash 1214** | **$0.065** | **$6.49** |
| DeepSeek V4 Pro + Gemini 3.8 Flash | $0.083 | $8.25 |
| Premium: Claude Sonnet 5.5 + Gemini 3.8 Flash | $0.20 | $19.95 |

Run `cd studio && python -m m2lab.model_costs` on the Mac mini: once Studio has processed some files it prices
**your** average file from the local audit log (token counts only, never content).

## Before switching, check

1. **Zero-data-retention routing.** The policy only allows ZDR providers that don't train on data. The prices above
   are OpenRouter's header prices; if only some providers of a model are ZDR, the real price can be higher, or the
   model can be unavailable under the policy. Check each model's provider list on OpenRouter with ZDR on.
2. **Quality.** Run a few sample files with each pair (or the reviewer accuracy benchmark from item 2 of the same
   review, once merged) and compare findings before changing the default.
3. **Snapshot names.** `-1214` is a dated snapshot. Pinning it keeps results stable; the undated
   `deepseek/deepseek-v4.1-flash` follows new releases but costs $0.30 / $1.20 today.

## If approved, the switch is small

- `DEFAULT_OPENROUTER_MODEL` in `studio/m2lab/settings.py` and the placeholder in `client/static/studio/studio.js`.
- `EYES_DEFAULT` in `client/static/studio/studio.js`.
- The first-run screen shows the estimate ("about $0.07 a file") next to the model picker.
- README **Models** line.

## Sources (checked 18 Dec 2026)

- [DeepSeek V4 Pro on OpenRouter](https://openrouter.ai/deepseek/deepseek-v4-pro/api)
- [DeepSeek V4.1 Flash 1214 on OpenRouter](https://openrouter.ai/deepseek/deepseek-v4.1-flash-1214)
- [Claude Sonnet 5.5 vs Gemini 3.8 Flash on OpenRouter](https://openrouter.ai/compare/anthropic/claude-sonnet-5.5/google/gemini-3.8-flash)
- [Which DeepSeek V4 models take images (OpenRouter)](https://openrouter.ai/blog/insights/deepseek-v4-vision/)
- Claude Sonnet 4.5 at $3 / $15 is Anthropic's list price.
