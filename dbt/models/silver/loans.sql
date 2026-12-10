-- silver.loans: the current version of each loan. Bronze has one row per change (balance,
-- next due date, status move every month), so keep the latest one per loan.
with ranked as (
    select
        *,
        row_number() over (partition by loan_id order by updated_at desc, _load_date desc)
            as version_rank,
        count(*) over (partition by loan_id) as versions
    from {{ source('bronze', 'loans') }}
)

select
    loan_id,
    loan_number,
    borrower_id,
    product_code,
    principal_amount,
    interest_rate,
    term_months,
    origination_date,
    first_payment_date,
    monthly_payment,
    current_balance,
    status,
    closed_date,
    next_due_date,
    created_at,
    updated_at,
    versions
from ranked
where version_rank = 1
