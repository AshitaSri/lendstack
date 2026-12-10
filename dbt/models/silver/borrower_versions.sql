-- silver.borrower_versions: every captured version of every borrower, with personal data
-- protected. Gold builds the address history (SCD Type 2) from this, never from bronze.
--
-- Personal data (tagged 'pii' in the lending database):
--   ssn, email, phone      -> keyed hash (match and count people without seeing the value)
--   street address         -> keyed hash of the whole address (detects a move, hides where)
--   first/last name        -> dropped (no report needs them)
--   date of birth          -> birth year;  postal code -> first 3 digits (generalised:
--                             full birth date + 5-digit ZIP can single out one person)
-- Values are normalised before hashing, so formatting differences don't create new hashes.
with numbered as (
    select
        *,
        -- the same version can be captured twice (e.g. a re-run); keep one
        row_number() over (partition by borrower_id, updated_at order by _load_date) as copy_number
    from {{ source('bronze', 'borrowers') }}
)

select
    borrower_id,
    {{ pii_hash("regexp_replace(ssn, '[^0-9]', '')") }} as ssn_hash,
    {{ pii_hash("lower(trim(email))") }} as email_hash,
    {{ pii_hash("regexp_replace(phone, '[^0-9]', '')") }} as phone_hash,
    {{ pii_hash("lower(concat_ws('|', trim(address_line1), trim(city), state, postal_code))") }}
        as address_hash,
    year(date_of_birth) as birth_year,
    state,
    substr(postal_code, 1, 3) as zip3,
    annual_income,
    credit_score,
    email is null as email_missing,
    phone is null as phone_missing,
    created_at,
    updated_at as valid_from,  -- this version is true from this moment
    _load_date as loaded_on
from numbered
where copy_number = 1
