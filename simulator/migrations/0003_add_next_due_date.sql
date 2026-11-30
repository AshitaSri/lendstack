-- 0003: track each loan's next unpaid installment ("next payment due date" in a servicing system).
-- The business-day simulator needs it to know which installment a payment pays and how late it is.
-- This is a NEW migration on purpose: 0001 has already run everywhere and must never be edited.

alter table lending.loans add column next_due_date date;

-- Fill it in for loans that already exist (the starting book). For those, updated_at is the last
-- due date paid, or the origination date if nothing was due yet. So the next due date is the
-- 1st of the month after updated_at, but never earlier than the loan's first payment date.
update lending.loans
set next_due_date = greatest(
        first_payment_date,
        (date_trunc('month', updated_at at time zone 'UTC') + interval '1 month')::date
    )
where status = 'active';

-- From now on: active loans always have a next due date, closed loans never do.
alter table lending.loans
    add constraint loans_next_due_date_matches_status
    check ((status = 'active') = (next_due_date is not null));
