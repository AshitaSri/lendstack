-- 0005: the answer key also records problems in the payment processor's daily CSV files.
-- (A new migration, because 0004 has already run everywhere.)

alter table sim_truth.injected_events drop constraint injected_events_kind_check;

alter table sim_truth.injected_events add constraint injected_events_kind_check
    check (kind in (
        'duplicate_payment',
        'late_arriving_payment',
        'missing_email',
        'missing_phone',
        'address_change',
        'file_duplicate_row',   -- the same line appears twice in a processor file
        'file_blank_method',    -- a line with an empty payment method
        'file_broken'           -- the whole file is unusable (missing column or cut off)
    ));
