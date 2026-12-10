-- Privacy guard: every hashed column holds a 64-character hex hash (or null), never a raw value
-- such as "123-45-6789" or "jane@example.com". Returns offending rows; zero rows = pass.
select borrower_id
from {{ ref('borrower_versions') }}
where not regexp_like(ssn_hash, '^[0-9a-f]{64}$')
   or not regexp_like(address_hash, '^[0-9a-f]{64}$')
   or (email_hash is not null and not regexp_like(email_hash, '^[0-9a-f]{64}$'))
   or (phone_hash is not null and not regexp_like(phone_hash, '^[0-9a-f]{64}$'))
