select borough, count(*) as requests
from {{ ref('stg_requests') }}
group by borough
