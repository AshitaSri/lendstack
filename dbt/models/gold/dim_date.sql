-- gold.dim_date: one row per calendar day, covering every date the facts use.
-- Reports group by these columns (month, quarter, weekday) instead of recomputing them.
with bounds as (
    select
        date_trunc('month', min(payment_date)) as first_day,
        last_day_of_month(max(payment_date)) as last_day
    from {{ ref('payments') }}
)

select
    day as date_day,
    year(day) as year,
    quarter(day) as quarter,
    month(day) as month,
    date_trunc('month', day) as month_start,
    format_datetime(day, 'MMMM') as month_name,
    day_of_week(day) as day_of_week,  -- 1 = Monday ... 7 = Sunday
    day_of_week(day) <= 5 as is_weekday
from bounds
cross join unnest(sequence(first_day, last_day, interval '1' day)) as t(day)
