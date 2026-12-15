# Your role: an Airflow user

You run Airflow 3 pipelines. In this container, set up Airflow (`airflow standalone` is fine) and
write a small DAG that downloads a public dataset one day at a time and transforms it in two steps.
Then, following only the link, add Sentinel to the pipeline the way its instructions suggest.

The fault to plant: on a later day, make the pipeline keep only half of that day's rows, run it,
and see whether Sentinel notices.
