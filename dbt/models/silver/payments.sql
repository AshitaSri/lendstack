-- silver.payments: one row per real payment.
--
-- Bronze keeps every row exactly as the lending database had it, including payments that an
-- integration bug wrote twice: same processor reference (external_ref), but a new payment_id.
-- So payment_id is unique even with duplicates; external_ref is the payment's real identity.
--
-- Rule: one row per external_ref, keep the first copy written (lowest payment_id). The fixed
-- order makes every re-run keep the same row.
with numbered as (
    select
        *,
        row_number() over (partition by external_ref order by payment_id) as copy_number,
        count(*) over (partition by external_ref) as copies_in_bronze
    from {{ source('bronze', 'payments') }}
)

select
    payment_id,
    loan_id,
    external_ref,
    due_date,
    payment_date,
    payment_method,
    amount,
    principal_amount,
    interest_amount,
    escrow_amount,
    late_fee_amount,
    created_at as recorded_at,
    -- Late-arriving: paid on one day, but only reached the database on a later day.
    payment_date < cast(created_at at time zone 'UTC' as date) as arrived_late,
    copies_in_bronze - 1 as duplicates_removed,
    _load_date as loaded_on
from numbered
where copy_number = 1
