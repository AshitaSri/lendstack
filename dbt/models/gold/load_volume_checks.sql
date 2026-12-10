-- gold.load_volume_checks: a simple volume alarm on the daily loads.
--
-- Watches loan_delinquency_daily: one row per active loan per business day, so its daily count
-- moves slowly (it tracks the size of the loan book). A sudden drop or jump against the previous
-- day means a load is incomplete or duplicated. (Payments are NOT watched this way: they are
-- naturally bunched around due dates, 3 to 735 a day, so a simple alarm would cry wolf.)
with daily as (
    select as_of_date, count(*) as rows_loaded
    from {{ ref('loan_delinquency_daily') }}
    group by 1
)

select
    as_of_date,
    rows_loaded,
    lag(rows_loaded) over (order by as_of_date) as previous_day_rows,
    round(
        cast(rows_loaded as double) / lag(rows_loaded) over (order by as_of_date) - 1, 4
    ) as change_vs_previous_day,
    abs(cast(rows_loaded as double) / lag(rows_loaded) over (order by as_of_date) - 1) > 0.10
        as is_anomaly  -- more than 10 % up or down in one business day
from daily
