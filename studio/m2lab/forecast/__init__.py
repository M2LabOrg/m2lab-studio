"""Forecasting harness for M2Lab Studio.

Drop a dated table (CSV or Excel). The agent proposes a forecast plan, you
approve or tweak it, and the harness profiles and cleans the data, backtests
classical, statistical and (optional) foundation models on the same rolling
windows, picks the most accurate, and forecasts with calibrated ranges. It
can make hierarchies add up, measure what drives the numbers, run what-if
scenarios, and explain the result in plain language with cited facts.

Core needs only numpy (plus openpyxl for Excel). statsforecast and the
foundation-model backends are optional extras.
"""

from .data import DataError, detect, detect_file, read_tables  # noqa: F401
from .harness import plan_for, run, slim  # noqa: F401
