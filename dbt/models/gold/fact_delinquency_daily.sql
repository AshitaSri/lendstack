-- gold.fact_delinquency_daily: how far behind each active loan was, per business day.
--
-- INCREMENTAL: the biggest table (one row per loan per day), so each run only rebuilds the
-- last few days instead of everything. "delete+insert" on (loan_id, as_of_date) first deletes
-- those days, then inserts them again, so re-running gives the same result (idempotent). The
-- 3-day look-back re-processes recent days in case a late row arrived.
{{ config(
    materialized='incremental',
    incremental_strategy='delete+insert',
    unique_key=['loan_id', 'as_of_date'],
    on_schema_change='fail'
) }}

select
    d.loan_id,
    d.as_of_date,
    l.product_code,
    b.borrower_key,
    d.days_past_due,
    d.amount_past_due,
    d.delinquency_bucket,
    d.days_past_due >= 30 as is_30_plus,
    d.days_past_due >= 90 as is_90_plus
from {{ ref('loan_delinquency_daily') }} as d
join {{ ref('loans') }} as l on l.loan_id = d.loan_id
left join {{ ref('dim_borrower') }} as b
    on b.borrower_id = l.borrower_id
    and d.created_at >= b.valid_from
    and (b.valid_to is null or d.created_at < b.valid_to)
{% if is_incremental() %}
where d.as_of_date >= (select max(as_of_date) - interval '3' day from {{ this }})
{% endif %}
