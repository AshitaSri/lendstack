-- SCD Type 2 rule: every borrower has exactly one current version. Returns violations; 0 = pass.
select borrower_id, count_if(is_current) as current_versions
from {{ ref('dim_borrower') }}
group by borrower_id
having count_if(is_current) <> 1
