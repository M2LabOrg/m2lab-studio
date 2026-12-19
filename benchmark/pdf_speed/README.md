# PDF speed and agent-mode benchmark

Can Studio read and review a PDF in a reasonable time, and at what cost? And does splitting the review between
agents (parallel subagents, or a LangGraph swarm) help?

- [`make_pdfs.py`](make_pdfs.py) builds three test PDFs: a fictitious pump station specification of 5, 30 and
  100 pages, with tables and formulas. All text is made up, with no planted mistakes.
- [`run.py`](run.py) times the free reading stages, or runs one Studio job per PDF through OpenRouter, with a
  per-job token and call cap and a spending stop shared across runs.
- [`../budget_session.py`](../budget_session.py) runs the whole plan under one budget.
- `M2LAB_AGENT_MODE` picks how the review is split: `single` (default), `parallel` or `swarm`.

## Results (19 Dec 2026, Mac mini, DeepSeek V4.1 Flash, one run each)

Whole session: **0.52 USD** (a first pass at tighter caps, 0.30 USD, plus a rerun at Studio's default caps,
0.22 USD). Nothing was retried.

### Speed: the whole job, reading plus the agent's review

| PDF | Reading only (no model) | Whole job with Flash | Pages per minute | Cost | Cost per page |
|---|---|---|---|---|---|
| 5 pages | 0.8 s | 63 s | 5 | $0.006 | $0.0012 |
| 30 pages | 3.2 s | 98 s | 18 | $0.017 | $0.0006 |
| 100 pages | 6.7 s | 148 s ¹ | 41 | $0.018 | $0.0002 |

Reading takes 0.07 to 0.16 s a page, about 900 pages a minute on the 100-page file. Almost all the job time is
the model. Each agent call resends about 47k tokens (the text it is working on plus two page pictures), which is
what drives the cost.
¹ The 100-page job reached the 600k-token per-job cap on its last calls and kept the rule findings.

### Single agent, parallel subagents, swarm (3 reviewer cases: a clean bracket, two judgement mistakes)

| Mode | Found | False alarms | Cases cut short | Cost | Time |
|---|---|---|---|---|---|
| Single agent | 2 of 2 | 21 | 2 of 3 | $0.06 | 223 s |
| Parallel subagents | 1 of 2 | 12 | 1 of 3 | $0.07 | 137 s |
| Swarm | 1 of 2 | 3 | 0 of 3 | $0.03 | 61 s |

On the 30-page PDF the swarm took 136 s and $0.029 (18 calls). Its intake agent did the extraction work
(5 corrections, 13 key facts, 22 graph links), then the reviewer found nothing, like the single agent on the
same clean document.

Three cases are too few for firm conclusions. The swarm looks promising: it was the fastest, cheapest and by far
the quietest mode, and the only one where no case was cut short. But it missed the pump bearing that differs from
the specification. A full 10-case run of all three modes would cost about 0.75 USD.
