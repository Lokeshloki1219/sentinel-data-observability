"""Sentinel: watches your pipeline runs, explains what broke, and offers safe fixes.

Start with :func:`observe_run`::

    from sentinel import SentinelStore, observe_run, load_intent
    store = SentinelStore("data/sentinel.duckdb")
    observe_run(store, load_intent("orders"), period_end=..., stages={"orders": df})
"""

from importlib import import_module

# Public name -> module that defines it. Loaded on first use, so `import sentinel` stays cheap
# and a submodule (e.g. sentinel.schemas) can be imported without loading the whole loop.
_PUBLIC = {
    "observe_run": "sentinel.orchestrator",
    "SentinelStore": "sentinel.observability.store",
    "load_intent": "sentinel.intent.parser",
    "IntentConfig": "sentinel.schemas",
    "OperationalSignals": "sentinel.schemas",
    "ExternalCheck": "sentinel.schemas",
    "JobStatus": "sentinel.schemas",
    "CheckStatus": "sentinel.schemas",
    "Incident": "sentinel.schemas",
}
__all__ = sorted(_PUBLIC)


def __getattr__(name: str):
    if name in _PUBLIC:
        return getattr(import_module(_PUBLIC[name]), name)
    raise AttributeError(f"module 'sentinel' has no attribute {name!r}")
