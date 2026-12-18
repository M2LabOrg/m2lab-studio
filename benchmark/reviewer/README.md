# Reviewer accuracy benchmark

Does Studio's review find real mistakes, and does it stay quiet when there are none?

Ten small engineering packages (a bracket drawing; a pump assembly drawing with its purchasing BOM and
specification) with **8 planted mistakes** and **2 clean cases**. All fictitious. Each case runs as one Studio
job through the real pipeline and policy gateway, and each finding is scored:

- **Found**: a finding names the planted mistake (matched by the patterns in [`cases.py`](cases.py)).
- **Missed**: no finding names it.
- **False alarm**: a critical, major or minor finding that names no planted mistake. Info findings don't count.

Mistakes come in two kinds:

- **Rule checks (5)**: revision mismatch, missing approval, no general tolerance, BOM quantity, a part missing
  from the BOM. The built-in rule checker should catch these with no AI at all.
- **Judgement (3)**: a title block material that contradicts the revision history, a shaft material that breaks
  the specification, a bearing that differs from the one the specification requires. These need reading across
  files and reasoning, which is the agent's job.

## Run it

```bash
pip install -e "./studio[dev]"
python benchmark/reviewer/run.py                                   # rules only: free, about 25 s
OPENROUTER_API_KEY=sk-or-... python benchmark/reviewer/run.py \
  --model deepseek/deepseek-v4-pro --model anthropic/claude-sonnet-5.5 --markdown
```

A model run costs a few cents per model with your key and follows your `m2lab-policy.yaml` if `M2LAB_POLICY`
points to it. Results are saved in [`results/`](results/) as JSON; `--markdown` prints the table for the README.

## Results

| Reviewer | Found | Rule checks | Judgement | False alarms | Precision | Cost | Date |
|---|---|---|---|---|---|---|---|
| rules only (no AI) | 5 of 8 | 5/5 | 0/3 | 0 | 1.0 | $0.00 | 2026-12-18 |

Model rows are added when the benchmark is run with a key.

## What it has found so far

Its first run found two Studio bugs, both fixed alongside it: a spreadsheet BOM whose last column is the quantity
was read twice (so every line looked duplicated), and a general tolerance stated in the drawing notes was still
reported as missing from the title block.
