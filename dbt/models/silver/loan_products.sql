-- silver.loan_products: the product list as of the latest load (bronze copies it every day).
select product_code, product_name, loan_type, rate_type, has_escrow
from {{ source('bronze', 'loan_products') }}
where _load_date = (select max(_load_date) from {{ source('bronze', 'loan_products') }})
