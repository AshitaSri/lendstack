-- 0002: the products LendStack sells. Fixed reference data, so it lives in a migration.
insert into lending.loan_products (product_code, product_name, loan_type, rate_type, has_escrow)
values
    ('MORTGAGE_30Y_FIXED', '30-year fixed-rate mortgage',   'mortgage', 'fixed',      true),
    ('MORTGAGE_15Y_FIXED', '15-year fixed-rate mortgage',   'mortgage', 'fixed',      true),
    ('MORTGAGE_5_1_ARM',   '5/1 adjustable-rate mortgage',  'mortgage', 'adjustable', true),
    ('AUTO_60M',           '60-month auto loan',            'auto',     'fixed',      false),
    ('PERSONAL_36M',       '36-month personal loan',        'personal', 'fixed',      false);
