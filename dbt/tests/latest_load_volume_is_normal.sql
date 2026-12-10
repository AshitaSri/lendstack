-- Volume alarm: warn if the NEWEST day's delinquency load moved more than 10 % against the
-- previous business day. A warning, not a failure: a big real-world change is possible, but a
-- person should look before trusting today's numbers.
{{ config(severity='warn') }}
select as_of_date, rows_loaded, previous_day_rows, change_vs_previous_day
from {{ ref('load_volume_checks') }}
where as_of_date = (select max(as_of_date) from {{ ref('load_volume_checks') }})
  and is_anomaly
