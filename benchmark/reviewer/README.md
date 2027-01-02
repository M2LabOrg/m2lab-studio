# Reviewer accuracy benchmark

Does Studio's review find real mistakes, and does it stay quiet when there are none?

Ten small engineering packages (a bracket drawing; a pump assembly drawing with its purchasing BOM and
specification) with **8 planted mistakes** and **2 clean cases**. All fictitious.

In all that is 20 small files, about 20 pages: 10 one-page PDF drawings, 5 one-sheet BOM spreadsheets with five
parts each, and 5 one-page specifications of about 65 words. They are variations of three documents (the bracket
drawing, the pump drawing with its BOM and the specification), each with at most one planted mistake.

Each case runs as one Studio job through the real pipeline and policy gateway, and each finding is scored:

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

The ten cases run side by side, each in its own process (`--jobs 1` runs them one by one). Almost all of a model
run is waiting on the model, so this brings the time down to about that of the slowest case. A model run costs from
about $0.20 to $1 with your key, depending on the model, and follows your `m2lab-policy.yaml` if `M2LAB_POLICY`
points to it. Add `--max-usd 0.30` to stop a run that costs more than that; the cases that
had finished are still scored. Results are saved in
[`results/`](results/) as JSON, with the severity of every finding and whether Studio shows it under "Also noticed"; `--markdown` prints the table for the README.

## Results

| Reviewer | Found | Rule checks | Judgement | False alarms | Precision | Cost | Time | Date |
|---|---|---|---|---|---|---|---|---|
| rules only (no AI) | 5 of 8 | 5/5 | 0/3 | 0 | 1.0 | $0.00 | 25 s | 2026-12-18 |
| deepseek/deepseek-v4-pro-0813 | 7 of 8 | 5/5 | 2/3 | 11 | 0.389 | $0.82 | 84 min ¹ | 2026-12-18 |
| deepseek/deepseek-v4.1-flash | 7 of 8 | 5/5 | 2/3 | 30 | 0.189 | $0.18 | 19 min | 2026-12-18 |
| deepseek/deepseek-v4.1-flash | 8 of 8 | 5/5 | 3/3 | 90 ² | 0.082 | $0.29 | 4 min | 2027-01-02 |
| deepseek/deepseek-v4.1-flash | 8 of 8 | 5/5 | 3/3 | 69 ³ | 0.104 | $0.28 | 3 min | 2027-01-02 |

Each model row is one run on one day through OpenRouter. Costs and times vary by model, provider and load.

¹ Run with the cases one after another, before they ran side by side; each case took 1.5 to 14 minutes,
almost all of it waiting on the model.

² Studio folds 55 of them under "Also noticed", which leaves 35 in the main list. None of the ten cases fell back to
rules only. The raw file of this run is not in `results/`.

³ The same day, with the "Missing details" card: 37 are folded under "Also noticed", and the 32 in the main list take
14 rows. None fell back. The raw file is not in `results/` either.

What the two model runs of 18 December show:

- Both found every rule mistake and 2 of the 3 judgement mistakes. Both missed the shaft material that breaks
  the specification.
- Many false alarms are reasonable engineering points that aren't planted mistakes, for example hot-dip
  galvanising after machining spoiling an H7 bore, or an M8 thread callout with no depth. Some are repeats in
  other words, and a few are misreadings (V4 Pro read the bolt callout M8x30 as a thread pitch of 30).
- V4.1 Flash costs about a fifth as much but raised almost three times as many false alarms, including 5 on
  the clean bracket. V4 Pro stayed quiet on the clean bracket but not on the clean pump.

What the two runs of 2 January show:

- V4.1 Flash found every planted mistake both times, including the shaft material, but did not raise fewer false alarms
  than in December: 90, then 69 with the same model and files, so runs differ a lot by chance.
- The "Missing details" card does not change what the model writes, only the room it takes: 32 remarks in 14 rows in the
  second run, and the 35 of the first run would take 16. Every planted contradiction kept its own row.
- The December run probably looked quieter than it was: in four of its ten cases the model raised nothing beyond the
  rules and cost very little, as if it had stopped early. That run did not record whether a case fell back.
- Many of the extra points are fair remarks about the sample files (no material in the parts list, galvanising not
  repeated on the drawing, no certificate named), and the same few come back in most cases.

## What it has found so far

Its first run found two Studio bugs, both fixed alongside it: a spreadsheet BOM whose last column is the quantity
was read twice (so every line looked duplicated), and a general tolerance stated in the drawing notes was still
reported as missing from the title block.
