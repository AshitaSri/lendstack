"""Default settings for the simulated lender. Change them here, or override on the command line."""

from datetime import date
from pathlib import Path

SEED = 42  # same seed -> same company, same days, same data
START_DATE = date(2026, 1, 1)  # the first simulated day; the loan book is "as of" this date
INITIAL_LOANS = 1_000  # loans the bank already has when the simulation starts
MAX_LOAN_AGE_MONTHS = 60  # existing loans were made up to 5 years before START_DATE

# Where the payment processor's daily CSV files land (git-ignored: data/ is never committed).
PROCESSOR_DIR = Path(__file__).resolve().parents[1] / "data" / "processor"
