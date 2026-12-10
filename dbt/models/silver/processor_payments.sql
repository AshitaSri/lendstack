-- silver.processor_payments: the payment processor's daily files, in OUR types and names.
--
-- Bronze keeps every line exactly as received: all text, the processor's own format.
--   txn_id,loan_no,paid_on,amount,method
--   TXN-3f9a0c1d2e4b,LN-00000042,01/05/2026,"$1,896.20",ACH
-- Silver turns it into real types, removes lines the file repeated, and flags blank methods.
-- (Files that broke the contract were quarantined in Phase 1 and never reached bronze.)
with numbered as (
    select
        *,
        -- A repeated line = the same transaction twice. Keep the first: earliest file, then line.
        row_number() over (partition by txn_id order by _load_date, _line_number) as copy_number,
        count(*) over (partition by txn_id) as copies_in_bronze
    from {{ source('bronze', 'processor_payments') }}
)

select
    txn_id as external_ref,  -- the processor's reference = our payments.external_ref
    loan_no as loan_number,
    cast(date_parse(paid_on, '%m/%d/%Y') as date) as payment_date,  -- US format 01/05/2026
    -- "$1,896.20" -> 1896.20: remove "$" and the thousands commas, then convert to a number
    cast(replace(replace(amount, '$', ''), ',', '') as decimal(12, 2)) as amount,
    nullif(lower(trim(method)), '') as payment_method,  -- "ACH" -> "ach", "" -> null
    trim(method) = '' as method_missing,
    copies_in_bronze - 1 as repeated_lines_removed,
    _file as source_file,
    _line_number as source_line,
    _load_date as loaded_on
from numbered
where copy_number = 1
