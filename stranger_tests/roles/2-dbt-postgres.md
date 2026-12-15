# Your role: a dbt user on Postgres

You run dbt models on Postgres at work. A Postgres server is reachable at `$PGHOST` as `$PGUSER`
with the password in `$PGPASSWORD` and database `$PGDATABASE`. Build a small dbt project: load a
public dataset with a date column into Postgres, one day at a time, and build two or three models
on it. Then, following only the link, set Sentinel up so it watches each dbt build.

The fault to plant: on a later day, load the data with one column's values blank (NULL) in every
row, build again, and see whether Sentinel notices.
