-- silver.fred_observations: interest rates from FRED, one value per series per date.
--
-- The loader re-downloads the last 30 days every time (FRED revises recent values), so bronze
-- has several copies of recent observations. Silver keeps the most recent download.
-- FRED writes "." for "no value" (e.g. a holiday); that becomes null.
with ranked as (
    select
        *,
        row_number() over (partition by series_id, date order by _fetched_at desc) as download_rank,
        count(*) over (partition by series_id, date) as downloads
    from {{ source('bronze', 'fred_observations') }}
)

select
    series_id,
    cast(date as date) as observation_date,
    cast(nullif(value, '.') as double) as value_percent,
    downloads,
    _fetched_at as fetched_at
from ranked
where download_rank = 1
