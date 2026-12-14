"""The dbt adapter's warehouse readers: one dtype per declared column type on every warehouse, the size
caps, and the checks on what goes into SQL. Postgres runs when SENTINEL_TEST_PG_URL is set; Snowflake
and BigQuery run against fake drivers (no account here), shaped like snowflake-connector-python 4.8
and google-cloud-bigquery 3.47."""

from __future__ import annotations

import sys
import types
import uuid
from collections import namedtuple
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import duckdb
import pandas as pd
import pyarrow as pa
import pytest

from sentinel.config import config
from sentinel.integrations import warehouses as wh
from sentinel.integrations.dbt import observe_dbt
from sentinel.integrations.warehouses import BOOL, FLOAT, INT, OTHER, TIME, TZ, Relation, _canonical, read_tables
from sentinel.observability.metrics import compute_metrics
from sentinel.observability.store import SentinelStore
from tests.test_dbt import DAY_END, FIXTURES, INTENT
from tests.test_store_backends import PG, _schema

FAR = date(9999, 12, 31)  # dbt snapshots close open rows with this


def test_each_declared_type_gets_one_dtype_whatever_its_values():
    df = pd.DataFrame({"i": pd.array([1, None], dtype="Int32"), "f": [Decimal("1.5"), None],
                       "b": [True, None], "tz": [datetime(9999, 12, 31, tzinfo=timezone.utc), None],
                       "d": [FAR, None], "s": ["x", None]}, dtype=object)
    out = _canonical(df, [INT, FLOAT, BOOL, TZ, TIME, OTHER])
    assert [str(t) for t in out.dtypes] == ["Int64", "float64", "boolean", "datetime64[us, UTC]",
                                           "datetime64[us]", "object"]
    assert out["tz"].iloc[0].year == 9999 and out["d"].iloc[0].year == 9999  # nanoseconds end in 2262


def _measure(df, intent=INTENT):
    # booleans aren't key columns: compute_metrics can't take percentiles of them (numpy bool or not)
    keys = [c for c in df.columns if str(df[c].dtype) not in ("boolean", "bool")]
    return compute_metrics("r", intent.dataset, "m", df, keys, intent=intent)


# ── DuckDB ────────────────────────────────────────────────────────────────────

def _duckdb_rows(con, with_null: bool):
    con.execute("CREATE OR REPLACE TABLE m (id BIGINT, ts TIMESTAMPTZ, valid_to DATE)")
    con.execute("INSERT INTO m VALUES (1, TIMESTAMPTZ '2026-12-01 10:00:00+00', DATE '9999-12-31')")
    con.execute(f"INSERT INTO m VALUES ({'NULL' if with_null else 2}, NULL, NULL)")


def test_duckdb_a_nullable_integer_without_nulls_today_raises_no_schema_alarm(tmp_path):
    path, store = str(tmp_path / "w.duckdb"), SentinelStore(":memory:")
    for day, with_null in ((0, True), (1, False)):
        with duckdb.connect(path) as con:
            for table in ("stg_requests", "requests_by_borough"):
                con.execute(f"CREATE OR REPLACE TABLE {table} (id BIGINT)")
                con.execute(f"INSERT INTO {table} VALUES (1), ({'NULL' if with_null else 2})")
        incidents = observe_dbt(store, INTENT, FIXTURES / "pass", path, period_end=DAY_END + timedelta(days=day),
                                delivery_id=f"d{day}", dbt_exit=0)
        assert not [a for i in incidents for a in i.anomalies if a.metric == "schema_hash"]


def test_duckdb_reads_the_same_types_in_any_time_zone_and_far_future_dates(tmp_path):
    path = str(tmp_path / "w.duckdb")
    with duckdb.connect(path) as con:
        _duckdb_rows(con, with_null=True)
    frames, _ = read_tables(path, {"m": Relation("main", "m", '"w"."main"."m"')})
    assert frames["m"]["valid_to"].iloc[0].year == 9999
    hashes = set()
    for zone in ("UTC", "America/Chicago", "Asia/Kolkata"):
        with duckdb.connect(path, read_only=True) as con:
            con.execute(f"SET TimeZone = '{zone}'")
            df = con.execute("SELECT * FROM m").fetchdf()
        out = _canonical(df, [wh._dtype_kind(t) for t in df.dtypes])
        assert out["ts"].iloc[0] == pd.Timestamp("2026-12-01 10:00", tz="UTC")
        hashes.add(_measure(out).schema_hash)
    assert len(hashes) == 1


def test_a_model_over_the_row_cap_is_skipped_and_the_run_is_still_recorded(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DBT_MAX_ROWS", 2)
    path, store = str(tmp_path / "w.duckdb"), SentinelStore(":memory:")
    with duckdb.connect(path) as con:
        con.execute("CREATE TABLE stg_requests AS SELECT * FROM range(3) t(id)")  # one over the cap
        con.execute("CREATE TABLE requests_by_borough AS SELECT * FROM range(2) t(id)")
    incidents = observe_dbt(store, INTENT, FIXTURES / "pass", path, period_end=DAY_END, dbt_exit=0)
    run_id = store.get_recent_run_ids(INTENT.dataset, 1)[0]
    assert set(store.run_stages(run_id)["data"]) == {"requests_by_borough"}  # measured; the big one isn't
    [anomaly] = [a for i in incidents for a in i.anomalies if i.stage == "stg_requests"]
    assert anomaly.metric == "external.sentinel_model_too_large" and anomaly.severity_hint.value == "low"
    assert "SENTINEL_DBT_MAX_ROWS" in anomaly.observed["message"]


def test_an_unknown_address_is_refused_with_its_password_masked():
    with pytest.raises(ValueError, match="Unsupported warehouse address") as err:
        read_tables("mysql://u:Secret1@db/w", {"m": Relation("s", "m", "s.m")})
    assert "Secret1" not in str(err.value)


# ── Postgres ──────────────────────────────────────────────────────────────────

@pytest.fixture
def pg():
    """(url, database, schema) with a table m holding every kind, NULLs in its second row."""
    if not PG:
        pytest.skip("set SENTINEL_TEST_PG_URL to run the Postgres cases")
    import psycopg
    name = "w_" + uuid.uuid4().hex[:10]
    _schema(PG, name)
    with psycopg.connect(PG, autocommit=True) as con:
        con.execute(f'CREATE TABLE "{name}".m (id bigint, n numeric(10,2), ok boolean, s text, '
                    "ts timestamptz, valid_to date)")
        con.execute(f'INSERT INTO "{name}".m VALUES (%s, 1.5, true, %s, %s, %s), (NULL, NULL, NULL, NULL, NULL, NULL)',
                    [2**53 + 1, "x", datetime(2026, 12, 1, 10, tzinfo=timezone.utc), FAR])
        db = con.info.dbname
    yield PG, db, name
    _schema(PG, name, drop=True)


def test_postgres_types_follow_the_declared_columns(pg):
    url, db, schema = pg
    frames, too_large = read_tables(url, {"m": Relation(schema, "m", f'"{db}"."{schema}"."m"')})
    df = frames["m"]
    assert too_large == {} and [str(t) for t in df.dtypes] == [
        "Int64", "float64", "boolean", "object", "datetime64[us, UTC]", "datetime64[us]"]
    assert df["id"].iloc[0] == 2**53 + 1 and df["valid_to"].iloc[0].year == 9999  # no float or ns detour
    measured = _measure(df)
    assert "n" in measured.numeric_stats and measured.null_rate["id"] == 0.5


def test_postgres_and_duckdb_measure_the_same_rows_alike(pg, tmp_path):
    url, db, schema = pg
    pg_df = read_tables(url, {"m": Relation(schema, "m", f'"{db}"."{schema}"."m"')})[0]["m"]
    path = str(tmp_path / "w.duckdb")
    with duckdb.connect(path) as con:
        con.execute("CREATE TABLE m (id BIGINT, n DECIMAL(10,2), ok BOOLEAN, s VARCHAR, ts TIMESTAMPTZ, valid_to DATE)")
        con.execute("INSERT INTO m VALUES (9007199254740993, 1.5, true, 'x', TIMESTAMPTZ '2026-12-01 10:00:00+00', "
                    "DATE '9999-12-31'), (NULL, NULL, NULL, NULL, NULL, NULL)")
    dk_df = read_tables(path, {"m": Relation("main", "m", "")})[0]["m"]
    a, b = _measure(pg_df), _measure(dk_df)
    assert (a.schema_hash, a.row_count, a.null_rate, a.numeric_stats) == (
        b.schema_hash, b.row_count, b.null_rate, b.numeric_stats)


def test_postgres_reads_are_read_only_and_stay_in_the_urls_database(pg):
    url, db, schema = pg
    with wh._postgres(url) as fetch, pytest.raises(ValueError, match="is in database 'other'"):
        fetch(Relation(schema, "m", f'"other"."{schema}"."m"'), 10)
    con = wh._connect_postgres(url, "warehouse")
    con.execute("SET default_transaction_read_only = on")
    import psycopg
    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        con.execute(f'CREATE TABLE "{schema}".x (i int)')
    con.close()


# ── Snowflake (fake driver) ───────────────────────────────────────────────────

Col = namedtuple("Col", "name type_code scale")
FIXED, REAL, TEXT, DATE_, TZ_, NTZ, BOOLEAN = 0, 1, 2, 3, 7, 8, 13


class _FakeSnowflake:
    """Answers each query with the next (arrow table, description) in *results*."""

    def __init__(self, results):
        self.results, self.sql, self.kwargs = list(results), [], None
        connector = types.ModuleType("snowflake.connector")
        connector.connect = self.connect
        constants = types.ModuleType("snowflake.connector.constants")
        constants.FIELD_ID_TO_NAME = {0: "FIXED", 1: "REAL", 2: "TEXT", 3: "DATE", 7: "TIMESTAMP_TZ",
                                      8: "TIMESTAMP_NTZ", 13: "BOOLEAN"}
        self.modules = {"snowflake.connector": connector, "snowflake.connector.constants": constants}

    def connect(self, **kwargs):
        self.kwargs = kwargs
        return self

    def cursor(self):
        fake = self

        class Cursor:
            description = None

            def execute(self, sql):
                fake.sql.append(sql)
                self.table, self.description = fake.results.pop(0)

            def fetch_arrow_all(self, force_return_table=False, force_microsecond_precision=False):
                assert force_return_table and force_microsecond_precision
                return self.table

            def close(self):
                pass
        return Cursor()

    def close(self):
        pass


@pytest.fixture
def snowflake(monkeypatch):
    def install(*results):
        fake = _FakeSnowflake(results)
        for name, module in fake.modules.items():
            monkeypatch.setitem(sys.modules, name, module)
        return fake
    return install


SF_URL = "snowflake://u:Secret1@acme-xy12/ANALYTICS?warehouse=WH&role=READER"


def test_snowflake_integers_keep_one_dtype_and_their_exact_value(snowflake):
    desc = [Col("ID", FIXED, 0), Col("AMOUNT", FIXED, 2), Col("AT", TZ_, None), Col("ON_DAY", DATE_, None)]
    narrow = pa.table({"ID": pa.array([1, None], pa.int8()), "AMOUNT": pa.array([Decimal("1.50"), None],
                       pa.decimal128(10, 2)), "AT": pa.array([datetime(9999, 12, 31, tzinfo=timezone.utc), None],
                       pa.timestamp("us", tz="UTC")), "ON_DAY": pa.array([FAR, None], pa.date32())})
    wide = narrow.set_column(0, "ID", pa.array([2**53 + 1, None], pa.int64()))
    fake = snowflake((narrow, desc), (wide, desc))
    rels = {"a": Relation("S", "A", "ANALYTICS.S.A"), "b": Relation("S", "B", '"ANALYTICS"."S"."B"')}  # both quotings
    frames, _ = read_tables(SF_URL, rels)
    assert fake.kwargs == {"user": "u", "password": "Secret1", "account": "acme-xy12", "database": "ANALYTICS",
                           "warehouse": "WH", "role": "READER"}
    assert fake.sql == [f"SELECT * FROM ANALYTICS.S.A LIMIT {config.DBT_MAX_ROWS + 1}",
                        f'SELECT * FROM "ANALYTICS"."S"."B" LIMIT {config.DBT_MAX_ROWS + 1}']
    assert list(frames["a"].dtypes) == list(frames["b"].dtypes)
    assert [str(t) for t in frames["a"].dtypes] == ["Int64", "float64", "datetime64[us, UTC]", "datetime64[us]"]
    assert frames["b"]["ID"].iloc[0] == 2**53 + 1  # no float detour
    assert "AMOUNT" in _measure(frames["a"]).numeric_stats


def test_a_relation_name_that_is_not_only_names_is_refused_before_any_query(snowflake):
    fake = snowflake()
    with pytest.raises(ValueError, match="unexpected table"):
        read_tables(SF_URL, {"a": Relation("S", "A", "ANALYTICS.S.A; DROP TABLE ANALYTICS.S.A")})
    assert fake.sql == []


def test_snowflake_errors_mask_the_password_and_a_missing_driver_names_its_extra(monkeypatch, snowflake):
    fake = snowflake()

    def refuse(**kwargs):
        raise RuntimeError("Incorrect username or password was specified.")
    fake.modules["snowflake.connector"].connect = refuse
    with pytest.raises(RuntimeError, match="Cannot open warehouse") as err:
        read_tables(SF_URL, {})
    assert "Secret1" not in str(err.value) and "***" in str(err.value)
    monkeypatch.setitem(sys.modules, "snowflake.connector", None)
    with pytest.raises(RuntimeError, match=r"sentinel-observability\[snowflake\]"):
        read_tables(SF_URL, {})


# ── BigQuery (fake driver) ────────────────────────────────────────────────────

Field = namedtuple("Field", "name field_type")


@pytest.fixture
def bigquery(monkeypatch):
    def install(*results):
        module = types.ModuleType("google.cloud.bigquery")
        module.sql, module.client = [], None

        class QueryJobConfig:
            def __init__(self, maximum_bytes_billed=None):
                self.maximum_bytes_billed = maximum_bytes_billed

        class Client:
            def __init__(self, project=None, location=None):
                module.client = (project, location)

            def query(self, sql, job_config=None):
                module.sql.append((sql, job_config.maximum_bytes_billed))
                answer = results[len(module.sql) - 1]
                if isinstance(answer, Exception):
                    raise answer
                table, schema = answer
                return types.SimpleNamespace(result=lambda: types.SimpleNamespace(
                    to_arrow=lambda: table, schema=schema))

            def close(self):
                pass
        module.Client, module.QueryJobConfig = Client, QueryJobConfig
        monkeypatch.setitem(sys.modules, "google.cloud.bigquery", module)
        return module
    return install


def test_bigquery_numeric_is_measured_and_a_table_over_the_bytes_cap_is_skipped(bigquery, monkeypatch):
    monkeypatch.setattr(config, "BIGQUERY_MAX_BYTES", 1000)
    over = Exception("400 Query exceeded limit for bytes billed: 1000.")
    over.errors = [{"reason": "bytesBilledLimitExceeded"}]
    table = pa.table({"id": pa.array([1, None], pa.int64()), "price": pa.array([Decimal("2.5"), None],
                      pa.decimal128(38, 9)), "at": pa.array([datetime(2026, 12, 1, tzinfo=timezone.utc), None],
                      pa.timestamp("us", tz="UTC"))})
    fake = bigquery((table, [Field("id", "INTEGER"), Field("price", "NUMERIC"), Field("at", "TIMESTAMP")]), over)
    frames, too_large = read_tables("bigquery://my-proj?location=EU", {
        "small": Relation("ds", "small", "`my-proj`.`ds`.`small`"),
        "big": Relation("ds", "big", "`my-proj`.`ds`.`big`")})
    assert fake.client == ("my-proj", "EU")
    assert fake.sql[0] == (f"SELECT * FROM `my-proj`.`ds`.`small` LIMIT {config.DBT_MAX_ROWS + 1}", 1000)
    assert [str(t) for t in frames["small"].dtypes] == ["Int64", "float64", "datetime64[us, UTC]"]
    assert "price" in _measure(frames["small"]).numeric_stats
    assert set(frames) == {"small"} and "SENTINEL_BIGQUERY_MAX_BYTES" in too_large["big"]


def test_a_missing_bigquery_driver_names_its_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, "google.cloud.bigquery", None)
    with pytest.raises(RuntimeError, match=r"sentinel-observability\[bigquery\]"):
        read_tables("bigquery://p", {})
