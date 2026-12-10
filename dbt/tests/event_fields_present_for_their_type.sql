-- Unpacking JSON fails silently: a misspelled field name just gives an empty column. This test
-- checks that every event has the fields its type must have. Returns broken events; 0 = pass.
select event_id, event_type
from {{ ref('borrower_events') }}
where (event_type = 'portal_login' and (device is null or session_minutes is null))
   or (event_type = 'email' and (email_template is null or email_opened is null))
   or (event_type = 'call' and (call_direction is null or call_reason is null or call_minutes is null))
   or (event_type = 'profile_update' and cardinality(fields_changed) = 0)
