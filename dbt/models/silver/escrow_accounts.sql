-- silver.escrow_accounts: the current version of each escrow account (latest update).
with ranked as (
    select
        *,
        row_number() over (
            partition by escrow_account_id order by updated_at desc, _load_date desc
        ) as version_rank
    from {{ source('bronze', 'escrow_accounts') }}
)

select escrow_account_id, loan_id, monthly_amount, balance, created_at, updated_at
from ranked
where version_rank = 1
