-- gold.reconcile_payments_vs_processor: our payments vs the processor's settlement files.
--
-- Two independent records of the same money: our lending database (silver.payments) and the
-- payment processor's daily files (silver.processor_payments). Every payment should appear in
-- both, on the same day, with the same amount. One row per payment reference with a status:
--   matched            both agree
--   amount_mismatch    both have it, amounts differ
--   day_mismatch       both have it, but on different days
--   only_in_lender     we recorded it, the processor's file for that day has no such line
--   no_processor_file  we recorded it, but that day's file was quarantined (broken), so it
--                      can't be checked: a known gap, not an error
--   only_in_processor  the processor settled money we never recorded
with ours as (
    select external_ref, amount, cast(recorded_at at time zone 'UTC' as date) as day
    from {{ ref('payments') }}
),

theirs as (
    select external_ref, amount, loaded_on as day
    from {{ ref('processor_payments') }}
),

file_days as (
    select distinct loaded_on as day from {{ ref('processor_payments') }}
)

select
    coalesce(o.external_ref, t.external_ref) as external_ref,
    o.day as our_day,
    t.day as processor_day,
    o.amount as our_amount,
    t.amount as processor_amount,
    case
        when o.external_ref is null then 'only_in_processor'
        when t.external_ref is null and o.day not in (select day from file_days)
            then 'no_processor_file'
        when t.external_ref is null then 'only_in_lender'
        when o.amount <> t.amount then 'amount_mismatch'
        when o.day <> t.day then 'day_mismatch'
        else 'matched'
    end as status
from ours as o
full outer join theirs as t on t.external_ref = o.external_ref
