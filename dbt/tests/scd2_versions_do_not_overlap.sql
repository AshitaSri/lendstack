-- SCD Type 2 rule: a borrower's versions follow each other without overlap or gap: each version
-- ends exactly when the next one starts. Returns violations; 0 = pass.
select borrower_id, version_number
from (
    select
        borrower_id,
        version_number,
        valid_to,
        lead(valid_from) over (partition by borrower_id order by valid_from) as next_valid_from
    from {{ ref('dim_borrower') }}
)
where valid_to is distinct from next_valid_from
