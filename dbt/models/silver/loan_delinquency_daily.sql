-- silver.loan_delinquency_daily: how far behind each active loan was, one row per loan per
-- business day. Rows are only ever added, so silver is a typed copy; the tests guard the key.
select
    loan_id,
    as_of_date,
    days_past_due,
    amount_past_due,
    delinquency_bucket,  -- current / 1-29 / 30-59 / 60-89 / 90-119 / 120+ (computed by Postgres)
    created_at,
    _load_date as loaded_on
from {{ source('bronze', 'loan_delinquency_daily') }}
