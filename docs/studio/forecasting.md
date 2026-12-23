# Forecasting in M2Lab Studio

Drop a CSV, Excel or OpenDocument (.ods) file with dates and numbers into the inbox (or into
`inbox/forecast/`) and the Studio proposes a forecasting plan. You approve or edit
it, and the harness then builds, tests and explains the forecast.

```bash
m2lab forecast --demo                 # sample retail data, offline, about 10 s
m2lab forecast sales.xlsx --target units --horizon 12 --hierarchy region,product \
    --drivers price,promo --scenario "Price up: price +10%" --explain
```

## What the harness does

| Step | What happens |
|---|---|
| Detect | Finds the date column, the frequency (daily to yearly), numeric columns, category columns, and wide or long layout. |
| Profile and clean | Gaps (filled by interpolation), trend and seasonal strength, growth per year, peak and trough season, intermittent demand, anomalies (robust z-score on the remainder of a classical decomposition; flagged, not removed unless asked). |
| Backtest | Rolling-origin evaluation over several windows. The model never sees data after its origin. |
| Compare | Naive, seasonal naive, drift, moving average, SES, damped Holt, Holt-Winters (additive and multiplicative), Theta, Comb, a driver regression, and with the `forecast` extra AutoETS, AutoARIMA and AutoTheta (statsforecast). A median ensemble of the top three competes too. |
| Score | MAE, RMSE, MAPE, sMAPE, MASE (scaled by the seasonal naive) and bias per model. The lowest MASE wins. |
| Intervals | 80% and 95% conformal intervals from the backtest errors, with their coverage measured on held-out windows. |
| Hierarchy | Forecasts for every node (for example region and product) reconciled so they add up: bottom-up, OLS, WLS or MinT shrinkage, chosen on the backtest. |
| Drivers | A panel log-log model with fixed effects estimates price elasticity and promotion lift with 95% ranges. |
| What-if | Scenarios such as `price +10%`, `promo = 1 from 2027-01` applied through the estimated effects. |
| Explain | A plain-language summary where every number cites a fact (`[FC3]`). With a model connected the wording can be rewritten, but a rewrite that adds a number or an unknown citation is rejected. |

Outputs go to `outbox/<job>/forecast/`: an HTML and Markdown report, `forecast.xlsx`,
`forecast.json` and SVG charts.

## In the Studio

The *Forecast and plan* recipe (folders `forecast/**`, `forecasts/**`, `planning/**`)
runs: read, privacy, checks, **forecast plan**, **your approval**, **forecast**,
report and knowledge base. The review card shows the plan as a numbered step list.
You can change the target, the horizon, the hierarchy, the drivers and the
what-if scenarios, then press *Approve and run the forecast*. The result card shows
the chart, the accuracy chips, the summary and the what-if table, with links to
the report and the Excel file.

## Foundation models (optional, opt-in)

Foundation models run as extra candidates in the same backtest, so they are only
chosen if they beat the classical models on your data. They are off by default.

```bash
pip install -e "studio[forecast-foundation]"
export M2LAB_FORECAST_BACKENDS=chronos,timesfm,tabicl,causalpfn
```

| Backend | Kind | Licence (code / weights) | Status |
|---|---|---|---|
| Chronos-2 / Chronos-Bolt (Amazon) | Time series | Apache-2.0 / Apache-2.0 | Allowed |
| TimesFM 2.5 (Google) | Time series | Apache-2.0 / Apache-2.0 | Allowed |
| TabICL v2 | Tabular (forecasting via lag features) | BSD-3-Clause / BSD-3-Clause | Allowed |
| CausalPFN | Causal (promotion effect per row) | CausalPFN License v1.0 (Apache wording) / Apache-2.0 | Allowed |
| TabPFN 2.6 / 3 (Prior Labs) | Tabular | weights non-commercial and gated | Needs `M2LAB_ALLOW_NONCOMMERCIAL_MODELS=1` |
| Moirai 2.0, TiRex, Do-PFN | | Non-commercial or unclear | Not offered |

`M2LAB_<KEY>_MODEL` (for example `M2LAB_CHRONOS_MODEL`) picks another checkpoint.
Licences were checked on 12 December 2026; check them again before redistributing
weights. `m2lab doctor` lists which backends are installed and enabled.

## Security

- Dropped files are untrusted: size, row and column limits, symlinks refused,
  spreadsheets read without formulas or macros.
- No raw data goes to a language model. The plan refinement sees column names
  and summary statistics only; the explanation sees the computed facts. Both go
  through the policy gateway (decide, redact, budget, audit).
- Exported reports escape all text, Excel cells cannot start a formula, and the
  report pages are served with a strict Content-Security-Policy.
