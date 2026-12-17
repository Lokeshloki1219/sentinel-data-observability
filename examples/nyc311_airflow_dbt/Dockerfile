# Airflow 3.4 with Sentinel installed under Airflow's own version pins, and dbt in a venv of its
# own (dbt pins libraries that Airflow pins differently). Built from the repository root:
#   docker compose build   (from this folder; compose sets the context)
# The web app's screens are built here, so the final image needs no Node.
FROM node:22-slim AS web
WORKDIR /src
COPY web/package.json web/package-lock.json /src/web/
RUN cd web && npm ci
COPY design /src/design
COPY web /src/web
RUN cd web && npm run build

FROM apache/airflow:3.4.0-python3.12

USER root
RUN mkdir -p /opt/sentinel-src && chown airflow:root /opt/sentinel-src
USER airflow

RUN python -m venv /opt/airflow/dbt-venv \
 && /opt/airflow/dbt-venv/bin/pip install --no-cache-dir "dbt-core==1.12.8" "dbt-duckdb==1.11.1"

COPY --chown=airflow:root pyproject.toml README.md LICENSE /opt/sentinel-src/
COPY --chown=airflow:root sentinel /opt/sentinel-src/sentinel
COPY --from=web --chown=airflow:root /src/sentinel/web/static /opt/sentinel-src/sentinel/web/static
RUN pip install --no-cache-dir "apache-airflow==3.4.0" "/opt/sentinel-src[dashboard,web,postgres]" \
    -c https://raw.githubusercontent.com/apache/airflow/constraints-3.4.0/constraints-3.12.txt
