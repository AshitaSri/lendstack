-- gold.fact_payment: one row per real payment (duplicates already removed in silver).
-- Linked to the borrower version that was true when the payment was recorded (point in time).
select
    p.payment_id,
    p.external_ref,
    p.loan_id,
    l.product_code,
    b.borrower_key,
    p.payment_date,
    p.due_date,
    date_diff('day', p.due_date, p.payment_date) as days_after_due,
    p.payment_method,
    p.amount,
    p.principal_amount,
    p.interest_amount,
    p.escrow_amount,
    p.late_fee_amount,
    p.arrived_late
from {{ ref('payments') }} as p
join {{ ref('loans') }} as l on l.loan_id = p.loan_id
left join {{ ref('dim_borrower') }} as b
    on b.borrower_id = l.borrower_id
    and p.recorded_at >= b.valid_from
    and (b.valid_to is null or p.recorded_at < b.valid_to)
