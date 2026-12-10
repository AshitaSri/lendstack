-- silver.borrower_events: borrower activity (portal logins, emails, calls, profile updates).
--
-- Bronze keeps the fields every event has as columns and everything else as raw JSON
-- (schema-on-read), because each event type has different fields. Silver reads that JSON into
-- typed columns: a column is empty (null) for event types that don't have that field.
-- New, unknown fields stay available in `payload`.
select
    event_id,
    event_type,
    borrower_id,
    loan_id,
    occurred_at,
    -- portal_login
    json_extract_scalar(payload, '$.device') as device,
    cast(json_extract_scalar(payload, '$.session_minutes') as integer) as session_minutes,
    -- email
    json_extract_scalar(payload, '$.template') as email_template,
    json_extract_scalar(payload, '$.subject') as email_subject,
    cast(json_extract_scalar(payload, '$.opened') as boolean) as email_opened,
    -- call
    json_extract_scalar(payload, '$.direction') as call_direction,
    json_extract_scalar(payload, '$.reason') as call_reason,
    json_extract_scalar(payload, '$.outcome') as call_outcome,
    cast(json_extract_scalar(payload, '$.duration_minutes') as integer) as call_minutes,
    -- late notices and collection calls
    cast(json_extract_scalar(payload, '$.days_past_due') as integer) as days_past_due,
    -- profile_update
    cast(json_extract(payload, '$.fields_changed') as array(varchar)) as fields_changed,
    payload,
    _load_date as loaded_on
from {{ source('bronze', 'borrower_events') }}
