-- gold.dim_borrower: one row per borrower VERSION (SCD Type 2).
--
-- When a borrower moves, the old row gets an end date (valid_to) and a new row starts. A fact
-- (a payment, a day of delinquency) links to the version that was true WHEN it happened, so a
-- Q1 report uses the Q1 address, not today's. borrower_key identifies one version.
-- No raw personal data: built from silver.borrower_versions (hashes, birth year, 3-digit ZIP).
select
    to_hex(md5(to_utf8(cast(borrower_id as varchar) || '|' || cast(valid_from as varchar))))
        as borrower_key,
    borrower_id,
    row_number() over (partition by borrower_id order by valid_from) as version_number,
    state,
    zip3,
    birth_year,
    annual_income,
    credit_score,
    address_hash,
    email_missing,
    phone_missing,
    valid_from,
    lead(valid_from) over (partition by borrower_id order by valid_from) as valid_to,
    lead(valid_from) over (partition by borrower_id order by valid_from) is null as is_current
from {{ ref('borrower_versions') }}
