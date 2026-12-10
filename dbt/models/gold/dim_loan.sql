-- gold.dim_loan: one row per loan, its current state (SCD Type 1: changes overwrite).
select
    loan_id,
    loan_number,
    borrower_id,
    product_code,
    principal_amount,
    interest_rate,
    term_months,
    origination_date,
    monthly_payment,
    current_balance,
    status,
    closed_date
from {{ ref('loans') }}
