-- silver.escrow_disbursements: tax and insurance bills paid from escrow. Rows are only ever
-- added (never changed), so silver is a typed copy; the tests guard against duplicates.
select
    disbursement_id,
    escrow_account_id,
    disbursement_date,
    disbursement_type,
    amount,
    created_at,
    _load_date as loaded_on
from {{ source('bronze', 'escrow_disbursements') }}
