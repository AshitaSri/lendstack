-- gold.delinquency_rate_by_month_product: THE question Phase 2 must answer.
--
-- Delinquency rate = the share of active loans that are 30+ days behind, measured on the last
-- business day of each month (the usual month-end snapshot), per product. Also 90+ days and
-- the money that is 30+ days overdue.
with month_end as (
    select date_trunc('month', as_of_date) as month, max(as_of_date) as measured_on
    from {{ ref('fact_delinquency_daily') }}
    group by 1
)

select
    m.month,
    m.measured_on,
    f.product_code,
    p.product_name,
    p.loan_type,
    count(*) as active_loans,
    count_if(f.is_30_plus) as loans_30_plus,
    round(cast(count_if(f.is_30_plus) as double) / count(*), 4) as rate_30_plus,
    count_if(f.is_90_plus) as loans_90_plus,
    round(cast(count_if(f.is_90_plus) as double) / count(*), 4) as rate_90_plus,
    coalesce(sum(f.amount_past_due) filter (where f.is_30_plus), 0) as amount_30_plus
from month_end as m
join {{ ref('fact_delinquency_daily') }} as f on f.as_of_date = m.measured_on
join {{ ref('dim_product') }} as p on p.product_code = f.product_code
group by 1, 2, 3, 4, 5
