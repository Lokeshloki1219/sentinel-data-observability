"""
Sentinel — real-world sources.

* **NYC 311 Service Requests** (NYC Open Data ``erm2-nwe9``, Socrata API, no key):
  one run per *complete* day.
* **Wikimedia EventStreams ``recentchange``** (public Server-Sent Events, no key):
  one run per wall-clock window.

Both build frames with a **fixed column list and fixed NumPy-semantics dtypes**
(``float64`` / ``object`` / ``datetime64[ns, UTC]``): Socrata omits null keys and
a stream window can have a field that is null on every row, so inferred dtypes
would change between runs and trip the schema check (``schema_hash`` includes
dtypes). Pandas nullable dtypes are avoided on purpose: row rules call
``.astype(bool)`` on ``DataFrame.eval`` results, which fails on ``pd.NA``.
"""

from __future__ import annotations

import collections
import json
import logging
import os
import queue
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

import pandas as pd
import requests

from sentinel.config import config

logger = logging.getLogger(__name__)

NYC_TZ = "America/New_York"

# ── Shared ─────────────────────────────────────────────────────────────────


def _frame(rows: List[Dict[str, Any]], cols: Dict[str, str], local_tz: Optional[str] = None) -> pd.DataFrame:
    """Rows → frame with exactly *cols* (name → "str" | "num" | "time"), in fixed dtypes.

    ``local_tz``: zone of naive timestamps (attached, then converted to UTC);
    ``None`` means the timestamps carry their own offset.
    """
    df = pd.DataFrame(rows, columns=list(cols))
    for col, kind in cols.items():
        if kind == "num":
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
        elif kind == "time":
            t = pd.to_datetime(df[col], errors="coerce", utc=local_tz is None)
            if local_tz:
                # ambiguous=False: the repeated DST hour is read as standard time (≤1 h off), never NaT.
                t = t.dt.tz_localize(local_tz, ambiguous=False, nonexistent="shift_forward")
            df[col] = t.dt.tz_convert("UTC").astype("datetime64[ns, UTC]")
        else:
            df[col] = df[col].astype(object)
    return df


def _require(batch: pd.DataFrame, cols: Dict[str, str], stage: str) -> pd.DataFrame:
    missing = set(cols) - set(batch.columns)
    if missing:
        raise ValueError(f"{stage}: batch is missing required columns: {sorted(missing)}")
    return batch.copy()


# ── NYC 311 ────────────────────────────────────────────────────────────────

SOCRATA_URL = "https://data.cityofnewyork.us/resource/erm2-nwe9.json"
NYC311_CACHE = config.DATA_DIR / "real" / "nyc311"
NYC311_COLS: Dict[str, str] = {
    "unique_key": "str", "created_date": "time", "closed_date": "time", "agency": "str",
    "complaint_type": "str", "descriptor": "str", "borough": "str", "incident_zip": "str",
    "status": "str", "open_data_channel_type": "str", "latitude": "num", "longitude": "num",
}
_PAGE_LIMIT = 50_000      # a 311 day is ~9-16k rows; hitting this would truncate the day
_ATTEMPTS = 5
_BACKOFF_S = 10.0         # Socrata answers 503 under load; retries after 10, 20, 30, 40 s
_NYC_BBOX = {"latitude": (40.45, 40.95), "longitude": (-74.30, -73.65)}


def _socrata(params: Dict[str, Any]) -> Tuple[Any, int]:
    """GET with retries on 5xx / connection errors. Returns (json, retries used)."""
    headers = {"X-App-Token": tok} if (tok := os.getenv("SOCRATA_APP_TOKEN")) else {}
    last: Exception = RuntimeError("no attempt made")
    for i in range(_ATTEMPTS):
        try:
            r = requests.get(SOCRATA_URL, params=params, headers=headers, timeout=120)
        except (requests.ConnectionError, requests.Timeout) as exc:
            last = exc
        else:
            if r.status_code < 500:
                r.raise_for_status()  # 4xx: a bad query, retrying won't help
                return r.json(), i
            last = requests.HTTPError(f"Socrata returned HTTP {r.status_code}", response=r)
        if i < _ATTEMPTS - 1:
            logger.warning("Socrata attempt %d failed (%s); retrying", i + 1, last)
            time.sleep(_BACKOFF_S * (i + 1))
    raise last


def nyc311_frame(rows: List[Dict[str, Any]]) -> pd.DataFrame:
    """Socrata rows → fixed frame; ``created_date``/``closed_date`` are NYC local time."""
    return _frame(rows, NYC311_COLS, local_tz=NYC_TZ)


def fetch_day(d: date, cache_dir: Path = NYC311_CACHE) -> Tuple[pd.DataFrame, int]:
    """All 311 requests created on NYC-local day *d*, and the retries it took.

    Call only for a day :func:`is_complete` accepted: the raw rows are cached, and
    a cached day is read back without touching the API.
    """
    path = cache_dir / f"{d.isoformat()}.json"
    if path.exists():
        return nyc311_frame(json.loads(path.read_text(encoding="utf-8"))), 0
    rows, retries = _socrata({
        "$select": ",".join(NYC311_COLS),
        "$where": f"created_date >= '{d.isoformat()}T00:00:00' AND "
                  f"created_date < '{(d + timedelta(days=1)).isoformat()}T00:00:00'",
        "$order": "unique_key",
        "$limit": _PAGE_LIMIT,
    })
    if len(rows) >= _PAGE_LIMIT:
        raise RuntimeError(f"311 day {d} hit the {_PAGE_LIMIT}-row page limit; it would be truncated")
    if not rows:
        raise RuntimeError(f"311 day {d} returned no rows; not caching it")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")  # written whole, then renamed: a crash never leaves half a day cached
    tmp.write_text(json.dumps(rows), encoding="utf-8")
    os.replace(tmp, path)
    return nyc311_frame(rows), retries


def daily_counts(start: date, end: date) -> Dict[date, int]:
    """Rows per created day in ``[start, end)`` (one grouped query)."""
    rows, _ = _socrata({
        "$select": "date_trunc_ymd(created_date) AS d, count(*) AS n",
        "$where": f"created_date >= '{start.isoformat()}T00:00:00' AND "
                  f"created_date < '{end.isoformat()}T00:00:00'",
        "$group": "d",
        "$limit": _PAGE_LIMIT,
    })
    return {date.fromisoformat(r["d"][:10]): int(r["n"]) for r in rows}


def is_complete(d: date, counts: Dict[date, int], history: int = 14) -> bool:
    """Day *d* is published in full once D+1 has ≥ 50% of a normal day.

    "Normal" = median of up to *history* days before *d*. A single row on D+1
    is not enough: the feed is loaded in chunks (on 9 Dec 2026 the newest day
    had 415 of ~11k rows).
    """
    prior = [n for day, n in sorted(counts.items()) if day < d][-history:]
    if not prior or not counts.get(d):  # an empty day isn't published yet: leave it to the overdue check
        return False
    return counts.get(d + timedelta(days=1), 0) >= 0.5 * median(prior)


def day_end_utc(d: date, tz: str = NYC_TZ) -> datetime:
    """End of day *d* in time zone *tz* (the midnight that follows), in UTC."""
    return pd.Timestamp(d + timedelta(days=1), tz=tz).tz_convert("UTC").to_pydatetime()


def nyc311_raw(batch: pd.DataFrame) -> pd.DataFrame:
    """Stage 1 — the day as published (fixed columns), validated for presence."""
    return _require(batch, NYC311_COLS, "nyc311_raw")


def nyc311_typed(raw: pd.DataFrame) -> pd.DataFrame:
    """Stage 2 — one row per request; coordinates outside NYC blanked; time to close."""
    df = raw.drop_duplicates(subset=["unique_key"]).reset_index(drop=True)
    for col, (lo, hi) in _NYC_BBOX.items():
        df[col] = df[col].where(df[col].between(lo, hi))
    df["hours_to_close"] = (df["closed_date"] - df["created_date"]).dt.total_seconds() / 3600.0
    return df


# ── Wikimedia recentchange ─────────────────────────────────────────────────

WIKI_URL = "https://stream.wikimedia.org/v2/stream/recentchange"
# Wikimedia asks clients for a descriptive User-Agent with contact details;
# the default carries none (no personal data), set SENTINEL_WIKI_UA to add them.
WIKI_UA = os.getenv("SENTINEL_WIKI_UA") or "Sentinel-observability/0.1 (data-quality research tool)"
# Never stored: user (holds IP addresses for anonymous edits), title, comment, URLs.
WIKI_COLS: Dict[str, str] = {
    "meta_id": "str", "event_time": "time", "type": "str", "namespace": "num", "wiki": "str",
    "bot": "num", "minor": "num", "length_old": "num", "length_new": "num",
}
_READ_TIMEOUT_S = 15      # a silent stream must not block window closing
_QUEUE_MAX = 200_000   # events held for a busy consumer (~75 min at ~43 events/s)
_SEEN_MAX = 100_000       # recent event ids kept for de-duplication (~40 min at ~43 events/s)


class StreamBlocked(RuntimeError):
    """Wikimedia refused the client (HTTP 403)."""


def _flatten(e: Dict[str, Any]) -> Dict[str, Any]:
    meta, length = e.get("meta") or {}, e.get("length") or {}
    return {"meta_id": meta.get("id"), "event_time": meta.get("dt"), "type": e.get("type"),
            "namespace": e.get("namespace"), "wiki": e.get("wiki"), "bot": e.get("bot"),
            "minor": e.get("minor"), "length_old": length.get("old"), "length_new": length.get("new")}


def wiki_frame(events: List[Dict[str, Any]]) -> pd.DataFrame:
    return _frame([_flatten(e) for e in events], WIKI_COLS)


def windows(
    seconds: float,
    get: Callable[..., Any] = requests.get,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator[Tuple[pd.DataFrame, int, datetime]]:
    """Yield ``(frame, reconnects, window_end)`` for each *seconds* of wall clock.

    A reader thread keeps reading the stream and stamps each event on arrival, so
    an event lands in the window it arrived in even while the caller is busy
    processing (several due windows are then yielded back to back). Windows close
    on the clock, not on arrivals, so a dead stream still yields (empty) windows.
    A dropped connection resumes with ``Last-Event-ID``; Wikimedia then replays
    what was missed, so ids are de-duplicated.
    """
    q: "queue.Queue[Tuple[float, Any]]" = queue.Queue(maxsize=_QUEUE_MAX)
    stop = threading.Event()
    publish = threading.Lock()  # held while an event is stamped and queued
    seen: "collections.OrderedDict[str, None]" = collections.OrderedDict()
    window_end = clock() + seconds
    threading.Thread(target=_read_stream, args=(get, clock, sleep, q, stop, publish),
                     daemon=True).start()
    held: Optional[Tuple[float, Any]] = None  # taken from the queue, belongs to a later window
    try:
        while True:
            events: List[Dict[str, Any]] = []
            reconnects = 0
            while True:
                if held is None:
                    try:
                        held = q.get(timeout=max(0.0, min(window_end - clock(), 0.5)))
                    except queue.Empty:
                        with publish:  # no event can be stamped before the cutoff and still be in flight
                            if q.empty() and clock() >= window_end:
                                break
                        continue
                arrived, item = held
                if arrived >= window_end:
                    break
                held = None
                if isinstance(item, BaseException):
                    raise item
                if item is None:
                    reconnects += 1
                else:
                    _accept(item, seen, events)
            yield wiki_frame(events), reconnects, datetime.fromtimestamp(window_end, timezone.utc)
            window_end += seconds
    finally:
        stop.set()


def _read_stream(get, clock, sleep, q: "queue.Queue[Tuple[float, Any]]", stop: threading.Event,
                 publish: threading.Lock) -> None:
    """Reader thread: put ``(arrival time, event)``; ``None`` marks a reconnect, an exception ends."""
    def put(item: Any) -> None:
        while not stop.is_set():
            with publish:
                if not q.full():
                    q.put_nowait((clock(), item))
                    return
            stop.wait(0.1)  # the consumer is far behind: stop reading (TCP holds the rest)

    last_id: Optional[str] = None
    failures = 0
    try:
        while not stop.is_set():
            headers = {"User-Agent": WIKI_UA, "Accept": "text/event-stream"}
            if last_id:
                headers["Last-Event-ID"] = last_id
            try:
                with get(WIKI_URL, headers=headers, stream=True, timeout=(10, _READ_TIMEOUT_S)) as r:
                    if r.status_code == 403:
                        raise StreamBlocked(
                            "Wikimedia refused the request (HTTP 403). Set SENTINEL_WIKI_UA to a descriptive "
                            "User-Agent with contact details (see the Wikimedia User-Agent policy).")
                    r.raise_for_status()
                    failures = 0
                    ev_id, data = None, []
                    for line in r.iter_lines(decode_unicode=True):
                        if stop.is_set():
                            return
                        if line:  # SSE: "field: value" lines; a blank line dispatches the event
                            field, _, value = line.partition(":")
                            value = value[1:] if value.startswith(" ") else value
                            if field == "id":
                                ev_id = value
                            elif field == "data":
                                data.append(value)
                        elif data:
                            last_id = ev_id or last_id
                            put(json.loads("\n".join(data)))
                            ev_id, data = None, []
            except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError,
                    requests.HTTPError) as exc:
                logger.warning("Wikimedia stream dropped (%s); reconnecting", exc)
                failures += 1
            put(None)
            if failures:
                sleep(min(2 ** failures, _READ_TIMEOUT_S))
    except BaseException as exc:  # StreamBlocked, bad JSON, ...: the consumer re-raises it
        put(exc)


def _accept(e: Dict[str, Any], seen: "collections.OrderedDict[str, None]", events: List[Dict[str, Any]]) -> None:
    meta = e.get("meta") or {}
    if meta.get("domain") == "canary":  # Wikimedia test events; the docs say to discard them
        return
    eid = meta.get("id")
    if eid in seen:  # replayed after a reconnect
        return
    if eid:
        seen[eid] = None
        if len(seen) > _SEEN_MAX:
            seen.popitem(last=False)
    events.append(e)


def wiki_raw(batch: pd.DataFrame) -> pd.DataFrame:
    """Stage 1 — the window's events (fixed columns), validated for presence."""
    return _require(batch, WIKI_COLS, "wiki_raw")


def wiki_typed(raw: pd.DataFrame) -> pd.DataFrame:
    """Stage 2 — one row per event; size of each change; bot flag as 0/1."""
    df = raw.drop_duplicates(subset=["meta_id"]).reset_index(drop=True)
    df["length_delta"] = df["length_new"] - df["length_old"]
    df["is_bot"] = df["bot"].fillna(0.0)
    return df
