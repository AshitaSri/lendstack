-- Privacy guard: silver must never contain a raw personal-data column (the ones tagged 'pii' in
-- the lending database). Returns any that appear; zero rows = pass.
-- depends_on: {{ ref('borrower_versions') }}
-- depends_on: {{ ref('borrowers') }}
select table_name, column_name
from lakehouse.information_schema.columns
where table_schema = 'silver'
  and column_name in (
      'first_name', 'last_name', 'date_of_birth', 'ssn',
      'email', 'phone', 'address_line1', 'postal_code'
  )
