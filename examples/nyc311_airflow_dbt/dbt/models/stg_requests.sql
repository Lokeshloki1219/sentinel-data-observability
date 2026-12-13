-- One NYC-local day of 311 requests, typed.
select
    unique_key,
    -- 311 publishes NYC local times without a zone: attach it, so they are moments.
    timezone('America/New_York', cast(created_date as timestamp)) as created_date,
    timezone('America/New_York', cast(closed_date as timestamp)) as closed_date,
    agency,
    complaint_type,
    descriptor,
    {% if var('demo_fault') %}null{% else %}borough{% endif %} as borough,
    incident_zip,
    status,
    open_data_channel_type,
    cast(latitude as double) as latitude,
    cast(longitude as double) as longitude
from {{ source('raw', 'requests') }}
where cast(created_date as date) = cast('{{ var("day") }}' as date)
