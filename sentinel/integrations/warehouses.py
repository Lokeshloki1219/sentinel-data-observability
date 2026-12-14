"""Read the tables a dbt build wrote: from a DuckDB file, Postgres, Snowflake or BigQuery.

Every table goes through one type step (:func:`_canonical`), so a column's dtype depends only on its
declared type, never on its values, its NULLs, the driver's chunking or this computer's time zone.
The schema check hashes those dtypes: anything else would raise false schema alarms.
"""

from __future__ import annotations

import importlib
import re
from contextlib import contextmanager
from typing import Callable, Dict, Iterator, List, NamedTuple, Tuple
from urllib.parse import parse_qsl, unquote, urlsplit

import duckdb
import pandas as pd

from sentinel.config import config
from sentinel.observability.store import _connect_postgres, display_db, is_postgres_url, quote_ident


class Relation(NamedTuple):
    schema: str
    alias: str
    relation_name: str  # as dbt rendered it for its warehouse, e.g. "db"."schema"."alias"


class TooLarge(Exception):
    """A model's table is over one of the caps: it is skipped, not read."""


INT, FLOAT, BOOL, TZ, TIME, OTHER = "int", "float", "bool", "tz", "time", "other"
Fetch = Callable[[Relation, int], Tuple[pd.DataFrame, List[str]]]


def read_tables(warehouse: str, relations: Dict[str, Relation]) -> Tuple[Dict[str, pd.DataFrame], Dict[str, str]]:
    """Each model's table, typed by :func:`_canonical`, and the models skipped as too large (name -> why).

    *warehouse* is a DuckDB file, or a ``postgresql://``, ``snowflake://`` or ``bigquery://`` URL.
    """
    url = str(warehouse)
    if is_postgres_url(url):
        opener = _postgres
    elif url.startswith("snowflake://"):
        opener = _snowflake
    elif url.startswith("bigquery://"):
        opener = _bigquery
    elif "://" in url:
        raise ValueError(f"Unsupported warehouse address '{display_db(url)}': use a DuckDB file, "
                         "or a postgresql://, snowflake:// or bigquery:// URL")
    else:
        opener = _duckdb
    cap = config.DBT_MAX_ROWS
    frames: Dict[str, pd.DataFrame] = {}
    too_large: Dict[str, str] = {}
    with opener(url) as fetch:
        for name, rel in relations.items():
            try:
                df, kinds = fetch(rel, cap + 1)  # one row over the cap tells it apart, memory stays bounded
            except TooLarge as exc:
                too_large[name] = str(exc)
                continue
            if len(df) > cap:
                too_large[name] = f"more than {cap:,} rows (SENTINEL_DBT_MAX_ROWS)"
                continue
            frames[name] = _canonical(df, kinds)
    return frames, too_large


def _canonical(df: pd.DataFrame, kinds: List[str]) -> pd.DataFrame:
    """One dtype per declared kind. Times are in microseconds: nanoseconds end in 2262, and dbt
    snapshots close open rows with 9999-12-31."""
    out = {}
    for i, (col, kind) in enumerate(zip(df.columns, kinds)):
        s = df.iloc[:, i]
        if kind == INT:
            s = s.astype("Int64")
        elif kind == FLOAT:
            s = pd.to_numeric(s, errors="coerce").astype("float64")  # Decimals too
        elif kind == BOOL:
            s = s.astype("boolean")
        elif kind == TZ:
            s = (s.dt.tz_convert("UTC") if isinstance(s.dtype, pd.DatetimeTZDtype) else s.astype(object)).astype(
                "datetime64[us, UTC]")  # not to_datetime: it goes through nanoseconds and overflows on 9999
        elif kind == TIME:
            s = (s if pd.api.types.is_datetime64_dtype(s) else s.astype(object)).astype("datetime64[us]")
        else:
            s = s.astype(object)
        out[col] = s
    return pd.DataFrame(out, index=df.index)


def _parts(relation_name: str, part: str) -> List[str]:
    """The dotted parts of a dbt relation name, refused unless it is only identifiers (it goes into SQL)."""
    if not re.fullmatch(rf"(?:{part})(?:\.(?:{part})){{1,2}}", relation_name or ""):
        raise ValueError(f"run_results.json names an unexpected table: {relation_name!r}")
    return re.findall(part, relation_name)


_SQL_PART = r'"(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_$]*'  # "quoted" or plain, as Postgres and Snowflake write them
_BQ_PART = r"`[^`\\\r\n]+`|[A-Za-z0-9_]+(?:-[A-Za-z0-9_]+)*"  # backticks take string escapes; -- is a comment


@contextmanager
def _duckdb(path: str) -> Iterator[Fetch]:
    with duckdb.connect(path, read_only=True) as con:
        def fetch(rel: Relation, limit: int):
            # DuckDB's catalog is named after the file, so dbt's three-part name isn't used here.
            table = f"{quote_ident(rel.schema)}.{quote_ident(rel.alias)}"
            df = con.execute(f"SELECT * FROM {table} LIMIT {limit}").fetchdf()
            return df, [_dtype_kind(t) for t in df.dtypes]
        yield fetch


def _dtype_kind(dtype) -> str:
    if pd.api.types.is_bool_dtype(dtype):
        return BOOL
    if pd.api.types.is_integer_dtype(dtype):
        return INT
    if pd.api.types.is_float_dtype(dtype):  # DuckDB returns DECIMAL as float64
        return FLOAT
    if isinstance(dtype, pd.DatetimeTZDtype):
        return TZ
    return TIME if pd.api.types.is_datetime64_dtype(dtype) else OTHER


_PG_KINDS = {20: INT, 21: INT, 23: INT, 700: FLOAT, 701: FLOAT, 1700: FLOAT, 16: BOOL,
             1184: TZ, 1114: TIME, 1082: TIME}  # type OIDs: int8/2/4, float4/8, numeric, bool, timestamptz, ...


@contextmanager
def _postgres(url: str) -> Iterator[Fetch]:
    con = _connect_postgres(url, "warehouse")
    try:
        con.execute("SET default_transaction_read_only = on")  # not options=: that would replace the URL's own
        def fetch(rel: Relation, limit: int):
            parts = _parts(rel.relation_name, _SQL_PART)
            if len(parts) == 3:
                db = parts[0][1:-1].replace('""', '"') if parts[0].startswith('"') else parts[0].lower()
                if db != con.info.dbname:
                    raise ValueError(f"{rel.relation_name} is in database '{db}', but the warehouse URL "
                                     f"connects to '{con.info.dbname}'")
            with con.cursor() as cur:
                cur.execute(f"SELECT * FROM {rel.relation_name} LIMIT {limit}")
                # object: no float detour for nullable integers (2**53 + 1 stays exact)
                df = pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description], dtype=object)
                return df, [_PG_KINDS.get(c.type_code, OTHER) for c in cur.description]
        yield fetch
    finally:
        con.close()


def _from_arrow(table) -> pd.DataFrame:
    """Arrow to pandas with integers kept as nullable Int64: the default turns a nullable integer
    column into float64 and loses digits above 2**53."""
    import pyarrow as pa
    return table.to_pandas(types_mapper=lambda t: pd.Int64Dtype() if pa.types.is_integer(t) else None)


def _snowflake_kind(column, names) -> str:
    name = names.get(column.type_code, "")
    if name == "FIXED":
        return INT if not column.scale else FLOAT
    return {"REAL": FLOAT, "BOOLEAN": BOOL, "TIMESTAMP_TZ": TZ, "TIMESTAMP_LTZ": TZ, "TIMESTAMP_NTZ": TIME,
            "TIMESTAMP": TIME, "DATE": TIME}.get(name, OTHER)


@contextmanager
def _snowflake(url: str) -> Iterator[Fetch]:
    """snowflake://user:password@account/database?warehouse=W&role=R (other query keys go to connect())."""
    try:
        connector = importlib.import_module("snowflake.connector")
        names = importlib.import_module("snowflake.connector.constants").FIELD_ID_TO_NAME
        import pyarrow as pa
    except ImportError as exc:
        raise RuntimeError("Snowflake needs: pip install 'sentinel-observability[snowflake]'") from exc
    u = urlsplit(url)
    try:
        con = connector.connect(user=unquote(u.username or ""), password=unquote(u.password or ""),
                                account=u.hostname, database=u.path.strip("/") or None, **dict(parse_qsl(u.query)))
    except Exception as exc:
        raise RuntimeError(f"Cannot open warehouse '{display_db(url)}': {display_db(str(exc))}") from None
    try:
        def fetch(rel: Relation, limit: int):
            _parts(rel.relation_name, _SQL_PART)
            cur = con.cursor()
            try:
                cur.execute(f"SELECT * FROM {rel.relation_name} LIMIT {limit}")
                # microseconds: nanosecond Arrow timestamps overflow on snapshots' 9999-12-31. Each chunk
                # keeps its integers at the narrowest width that fits, and fetch_arrow_all joins chunks
                # without widening, so a table over several chunks would fail: join them here.
                chunks = list(cur.fetch_arrow_batches(force_microsecond_precision=True))
                table = (pa.concat_tables(chunks, promote_options="permissive") if chunks else
                         cur.fetch_arrow_all(force_return_table=True, force_microsecond_precision=True))
                df = _from_arrow(table)
                return df, [_snowflake_kind(c, names) for c in cur.description]
            finally:
                cur.close()
        yield fetch
    finally:
        con.close()


_BQ_KINDS = {"INTEGER": INT, "INT64": INT, "FLOAT": FLOAT, "FLOAT64": FLOAT, "NUMERIC": FLOAT, "BIGNUMERIC": FLOAT,
             "DECIMAL": FLOAT, "BIGDECIMAL": FLOAT, "BOOLEAN": BOOL, "BOOL": BOOL, "TIMESTAMP": TZ,
             "DATETIME": TIME, "DATE": TIME}


@contextmanager
def _bigquery(url: str) -> Iterator[Fetch]:
    """bigquery://project[?location=EU], signed in with Google's default credentials."""
    try:
        bigquery = importlib.import_module("google.cloud.bigquery")
    except ImportError as exc:
        raise RuntimeError("BigQuery needs: pip install 'sentinel-observability[bigquery]'") from exc
    u = urlsplit(url)
    client = bigquery.Client(project=u.hostname, location=dict(parse_qsl(u.query)).get("location"))
    limit_bytes = config.BIGQUERY_MAX_BYTES
    try:
        def fetch(rel: Relation, limit: int):
            _parts(rel.relation_name, _BQ_PART)
            job = bigquery.QueryJobConfig(maximum_bytes_billed=limit_bytes)  # LIMIT doesn't cut the bytes billed
            try:
                rows = client.query(f"SELECT * FROM {rel.relation_name} LIMIT {limit}", job_config=job).result()
            except Exception as exc:
                reasons = {e.get("reason") for e in getattr(exc, "errors", None) or []}
                if "bytesBilledLimitExceeded" in reasons or "bytesBilledLimitExceeded" in str(exc):
                    raise TooLarge(f"reading it would bill more than {limit_bytes:,} bytes "
                                   "(SENTINEL_BIGQUERY_MAX_BYTES)") from None
                raise
            return _from_arrow(rows.to_arrow()), [OTHER if f.mode == "REPEATED" else _BQ_KINDS.get(f.field_type, OTHER)
                                                for f in rows.schema]
        yield fetch
    finally:
        client.close()
