-- silver.borrowers: the current version of each borrower (latest valid_from).
with ranked as (
    select
        *,
        row_number() over (partition by borrower_id order by valid_from desc) as version_rank,
        count(*) over (partition by borrower_id) as versions
    from {{ ref('borrower_versions') }}
)

select
    borrower_id,
    ssn_hash,
    email_hash,
    phone_hash,
    address_hash,
    birth_year,
    state,
    zip3,
    annual_income,
    credit_score,
    email_missing,
    phone_missing,
    created_at,
    valid_from as last_changed_at,
    versions
from ranked
where version_rank = 1
