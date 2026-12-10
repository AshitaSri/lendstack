-- gold.dim_product: the loan products (mortgage, auto, personal).
select product_code, product_name, loan_type, rate_type, has_escrow
from {{ ref('loan_products') }}
