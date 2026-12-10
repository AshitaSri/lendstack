-- silver.cfpb_complaints: public consumer complaints about lenders (CFPB), one row per complaint.
--
-- Each download covers a window that overlaps the previous one, so bronze has several copies of
-- recent complaints; silver keeps the most recent (the company's response can change).
-- The consumer's ZIP code is not kept: no report needs it.
with ranked as (
    select
        *,
        row_number() over (partition by complaint_id order by _fetched_at desc) as download_rank,
        count(*) over (partition by complaint_id) as downloads
    from {{ source('bronze', 'cfpb_complaints') }}
)

select
    complaint_id,
    cast(from_iso8601_timestamp(date_received) as date) as date_received,
    cast(from_iso8601_timestamp(json_extract_scalar(payload, '$.date_sent_to_company')) as date)
        as date_sent_to_company,
    product,
    json_extract_scalar(payload, '$.sub_product') as sub_product,
    json_extract_scalar(payload, '$.issue') as issue,
    json_extract_scalar(payload, '$.sub_issue') as sub_issue,
    json_extract_scalar(payload, '$.company') as company,
    json_extract_scalar(payload, '$.state') as state,
    json_extract_scalar(payload, '$.submitted_via') as submitted_via,
    json_extract_scalar(payload, '$.company_response') as company_response,
    json_extract_scalar(payload, '$.timely') = 'Yes' as timely_response,
    json_extract_scalar(payload, '$.tags') as tags,
    downloads,
    _fetched_at as fetched_at
from ranked
where download_rank = 1
