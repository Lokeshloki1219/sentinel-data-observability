"""
Sentinel — Normative Data Schemas (Section 7 of Technical Spec).

All Pydantic models defined here are the single source of truth for
field names, types, and semantics.  Every module imports from here.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, field_validator, model_serializer, model_validator


class _Model(BaseModel):
    # JSON has no infinity or NaN: by default they are written as null, which a float field can't read back.
    model_config = {"ser_json_inf_nan": "strings"}


def _utcnow() -> datetime:
    """Timezone-aware UTC now (replaces the deprecated ``datetime.utcnow``)."""
    return datetime.now(timezone.utc)


# ── Enums ──────────────────────────────────────────────────────────────────

class Criticality(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"
    critical = "critical"


class JobStatus(str, Enum):
    success = "success"
    failed = "failed"
    skipped = "skipped"
    running = "running"
    retrying = "retrying"
    upstream_failed = "upstream_failed"   # not run because a job it depends on failed


class CheckType(str, Enum):
    freshness = "freshness"
    volume = "volume"
    schema = "schema"
    null_rate = "null_rate"
    distribution = "distribution"
    validity = "validity"          # value out of plausible range
    uniqueness = "uniqueness"      # duplicate rows on a key
    operational = "operational"    # job failed/slow/retried (OOM, timeout, …)
    external = "external"          # a check the team's own tooling ran (e.g. a dbt test)


class CheckStatus(str, Enum):
    pass_ = "pass"
    fail = "fail"
    warn = "warn"
    error = "error"
    not_run = "not_run"   # skipped: not stored, so it never confirms a recovery


class SeverityLevel(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"
    critical = "critical"


class CausedBy(str, Enum):
    data_source = "data_source"
    upstream_job = "upstream_job"
    schema_change = "schema_change"
    pipeline_logic = "pipeline_logic"
    infrastructure = "infrastructure"   # OOM / timeout / compute / resource exhaustion
    unknown = "unknown"


class ActionType(str, Enum):
    rerun_job = "rerun_job"
    quarantine_batch = "quarantine_batch"
    backfill = "backfill"
    none = "none"
    manual = "manual"


class RiskTier(str, Enum):
    safe = "safe"
    medium = "medium"
    risky = "risky"
    blocked = "blocked"


class GateType(str, Enum):
    one_click = "one_click"
    typed_confirmation = "typed_confirmation"
    blocked = "blocked"


class IncidentStatus(str, Enum):
    open = "open"
    awaiting_approval = "awaiting_approval"
    acted = "acted"
    resolved = "resolved"
    suppressed = "suppressed"
    acknowledged_manual = "acknowledged_manual"
    snoozed = "snoozed"
    rejected = "rejected"
    report_invalid = "report_invalid"


class DecisionType(str, Enum):
    approved = "approved"
    modified = "modified"
    rejected = "rejected"
    snoozed = "snoozed"


class ReasonCode(str, Enum):
    none = "none"
    not_a_problem = "not_a_problem"
    will_fix_manually = "will_fix_manually"
    wrong_diagnosis = "wrong_diagnosis"
    defer = "defer"


class ResolutionMethod(str, Enum):
    action = "action"
    manual = "manual"
    auto = "auto"
    none = "none"


class SuppressionEffect(str, Enum):
    suppress = "suppress"
    raise_threshold = "raise_threshold"


class AuditEvent(str, Enum):
    anomaly_detected = "anomaly_detected"
    incident_created = "incident_created"
    anomaly_attached = "anomaly_attached"
    report_generated = "report_generated"
    gate_evaluated = "gate_evaluated"
    action_proposed = "action_proposed"
    resolution_recorded = "resolution_recorded"
    action_executed = "action_executed"
    action_failed = "action_failed"
    action_undone = "action_undone"
    outcome_recorded = "outcome_recorded"
    suppression_created = "suppression_created"
    user_added = "user_added"
    user_removed = "user_removed"
    password_reset = "password_reset"
    signed_in = "signed_in"
    sign_in_failed = "sign_in_failed"
    mode_changed = "mode_changed"


class ActorType(str, Enum):
    system = "system"
    human = "human"


# ── 7.1  IntentConfig ──────────────────────────────────────────────────────

class ExpectedVolume(_Model):
    min_rows: int = Field(ge=0)
    max_rows: int = Field(gt=0)

    @model_validator(mode="after")
    def _ordered(self):
        if self.min_rows > self.max_rows:
            raise ValueError(f"expected_volume: min_rows {self.min_rows} > max_rows {self.max_rows}")
        return self


class ColumnRange(_Model):
    min: float
    max: float

    @model_validator(mode="after")
    def _ordered(self):
        if self.min > self.max:
            raise ValueError(f"range min {self.min} > max {self.max}")
        return self


class RowRule(_Model):
    """A row-level business rule from the data owner: *expr* must hold on every row.

    *expr* and *where* are pandas ``DataFrame.eval`` expressions over the batch's
    columns, e.g. ``abs(newbalanceOrig - oldbalanceOrg + amount) <= 250``.
    Intent files are trusted configuration: review them like code.
    """
    name: str = Field(pattern=r"^[A-Za-z0-9_]+$")
    expr: str = Field(min_length=1)
    where: Optional[str] = None            # only rows matching this are checked
    max_violation_pct: float = Field(0.0, ge=0.0, le=1.0)


class JobLimits(_Model):
    """Duration / retry limits for one job that is not a data stage (e.g. a fetch task)."""
    max_duration_seconds: Optional[float] = Field(None, gt=0)
    max_retries: Optional[int] = Field(None, ge=0)


class IntentConfig(_Model):
    dataset: str
    owner: str
    consumers: List[str] = Field(default_factory=list)
    criticality: Criticality = Criticality.medium
    expected_schedule_cron: str = ""      # when a run is due (sentinel check-late); empty = not watched
    schedule_tz: Optional[str] = None       # the zone of that schedule; None = UTC
    late_after_minutes: int = 60            # how long after it is due a run may be recorded
    freshness_sla_minutes: int = 60
    key_columns: List[str] = Field(default_factory=list)
    accepted_null_pct: Dict[str, float] = Field(default_factory=dict)
    expected_volume: Optional[ExpectedVolume] = None
    # ── extended coverage (all optional; checks only fire when configured) ──
    expected_ranges: Dict[str, ColumnRange] = Field(default_factory=dict)  # validity
    unique_key: List[str] = Field(default_factory=list)                    # uniqueness
    max_duration_seconds: Optional[float] = None                           # operational: timeout
    max_retries: Optional[int] = None                                      # operational: retry storm
    # Duration, retry and slowness checks apply to data stages and to the jobs named here
    # (with their own limits); every other job is only checked for failing.
    job_limits: Dict[str, JobLimits] = Field(default_factory=dict)
    # ── client rules (data contract) ──
    event_time_column: Optional[str] = None      # explicit freshness column (else a datetime column)
    # Set when event_time_column counts hours since this moment (PaySim's `step`).
    event_time_hours_since: Optional[datetime] = None
    row_rules: List[RowRule] = Field(default_factory=list)
    accepted_values: Dict[str, List[Any]] = Field(default_factory=dict)
    mean_ranges: Dict[str, ColumnRange] = Field(default_factory=dict)  # e.g. a label rate
    # Daily datasets: compare each day only with earlier days of the same kind (weekend or weekday)
    # in this time zone. The run clock must be the end of the day (midnight that follows).
    weekend_baseline_tz: Optional[str] = None

    @model_validator(mode="after")
    def _sane(self):
        if self.event_time_hours_since is not None:  # a plain date means midnight UTC
            t = self.event_time_hours_since
            self.event_time_hours_since = (t.replace(tzinfo=timezone.utc) if t.tzinfo is None
                                           else t.astimezone(timezone.utc))
        for field in ("weekend_baseline_tz", "schedule_tz"):
            if (zone := getattr(self, field)) is None:  # "" is a typo, not "off": leave the key out for off
                continue
            try:
                ZoneInfo(zone)  # an unknown zone fails at load, not mid-run
            except (KeyError, ValueError, OSError) as exc:  # "America" is a folder: OSError
                raise ValueError(f"unknown {field} {zone!r} "
                                 "(or this machine has no time-zone data: pip install tzdata)") from exc
        if self.late_after_minutes < 0:
            raise ValueError("late_after_minutes must be >= 0")
        if self.freshness_sla_minutes < 0:
            raise ValueError("freshness_sla_minutes must be >= 0 (0 disables the check)")
        for col, pct in self.accepted_null_pct.items():
            if not 0.0 <= pct <= 1.0:
                raise ValueError(f"accepted_null_pct[{col}] = {pct} is not a fraction in [0, 1]")
        if self.max_duration_seconds is not None and self.max_duration_seconds <= 0:
            raise ValueError("max_duration_seconds must be > 0")
        if self.max_retries is not None and self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        names = [r.name for r in self.row_rules]
        if len(names) != len(set(names)):
            raise ValueError("row_rules names must be unique")
        return self


# ── 7.2  RunMetrics ───────────────────────────────────────────────────────

class ColumnSchema(_Model):
    name: str
    dtype: str
    without_gaps: str = ""  # the type its values would have without empty ones; "any" = no rows

    @model_serializer(mode="wrap")
    def _short(self, handler):  # leave the usual "" out: every column is stored and sent to the AI
        data = handler(self)
        if not self.without_gaps:
            data.pop("without_gaps", None)
        return data

    def retyped_from(self, before: "ColumnSchema") -> bool:
        """True when the type changed, and empty values in the column don't explain it."""
        # shortcut: a type change right after a day without rows is missed; compare with the last day
        # that had rows if that matters.
        now, then = {self.dtype, self.without_gaps} - {""}, {before.dtype, before.without_gaps} - {""}
        return not (now & then or "any" in now | then)


class NumericStats(_Model):
    mean: float
    std: float
    p05: float
    p50: float
    p95: float
    min: float
    max: float


class RunMetrics(_Model):
    run_id: str
    dataset: str
    stage: str
    ts_run: datetime
    event_time_max: Optional[datetime] = None
    row_count: int
    freshness_minutes: Optional[float] = None
    schema_hash: str
    schema_: List[ColumnSchema] = Field(alias="schema")
    null_rate: Dict[str, float] = Field(default_factory=dict)
    numeric_stats: Dict[str, NumericStats] = Field(default_factory=dict)
    categorical_dist: Dict[str, Dict[str, float]] = Field(default_factory=dict)
    duplicate_rate: float = 0.0    # fraction of rows duplicated on the uniqueness key
    # contract rules: "rule.<name>" / "accepted_values.<col>" → violating fraction;
    # None = the rule could not be evaluated on this batch
    rule_violations: Dict[str, Optional[float]] = Field(default_factory=dict)
    column_means: Dict[str, float] = Field(default_factory=dict)

    model_config = {"populate_by_name": True}

    @staticmethod
    def compute_schema_hash(columns: List[ColumnSchema]) -> str:
        """Stable hash of ordered [(name, dtype)]."""
        canonical = json.dumps(
            [(c.name, c.dtype) for c in sorted(columns, key=lambda c: c.name)],
            sort_keys=True,
        )
        return hashlib.sha256(canonical.encode()).hexdigest()[:16]


# ── 7.3  OperationalSignals ───────────────────────────────────────────────

# shortcut: the usual ways to write a password, not all of them; a secret scanner if one slips through.
_SECRETS = [re.compile(p, re.IGNORECASE) for p in (
    r"""(://[^:/@\s"']*:)(?!\d+/)[^\s"'/]*(?=@)""",  # in a URL; not a port
    r"\b(bearer\s+)[\w.~+/=-]{8,}",
    # password=x, "password": "x y", Pwd={x}, x-api-key: x. A bare "token: ..." is a parser's message.
    r"""((?:password|passwd|pwd|secret|token|(?:api|access|account)[_-]?key|authorization)[\w-]{0,30}"""
    r"""(?:["']?\s*(?:=|%3d)|["']\s*:|(?<!token):)\s*(?:(?:bearer|basic)\s+)?)"""
    r"""(?!\*\*\*)(?:"[^"]*"|'[^']*'|\{[^}]*\}|[^\s&;,)]+)""",
    # As a command's option: --password x, or '--password', 'x' in a list; then curl's -u user:x.
    r"""((?<![\w-])--?[\w-]{0,30}(?:password|passwd|pwd|secret|token|(?:api|access|account)[_-]?key)(?:["'],?)?\s+)"""
    r"""(?!\*\*\*|--)(?:"[^"]*"|'[^']*'|[^\s"']+)""",
    r"""((?<![\w-])(?:-u|--user)(?:["'],?)?\s+["']?[^\s:"']+:)(?!//|\*\*\*)[^\s"']+""",
)]


def _ends(text: str, size: int) -> str:
    """*text*, or its two ends when it is longer than *size*."""
    return text if len(text) <= size else f"{text[:size // 2]} … {text[-size // 2:]}"


class OperationalSignals(_Model):
    run_id: str = ""  # observe_run sets it
    job_name: str
    status: JobStatus
    started_at: datetime
    ended_at: Optional[datetime] = None
    duration_seconds: Optional[float] = None
    retries: int = 0
    exit_code: Optional[int] = None
    upstream_jobs: List[str] = Field(default_factory=list)
    error_message: str = ""  # why it failed; stored and sent to the AI, so kept short and without passwords

    @field_validator("error_message", mode="before")
    @classmethod
    def _short_and_without_passwords(cls, text: object) -> str:
        # The database takes neither NUL nor half a character (a file name that isn't UTF-8).
        text = str(text or "").replace("\x00", "").encode("utf-8", "replace").decode()
        # Hidden before the cut to 500: half a password would no longer look like one. The first cut
        # only bounds the work.
        text = _ends(text, 10_000)
        for secret in _SECRETS:
            text = secret.sub(r"\1***", text)
        return _ends(text, 500)


class ExternalCheck(_Model):
    """The result of a check the team's own tooling ran (a dbt test, a Great Expectations suite)."""
    name: str = Field(min_length=1)
    status: CheckStatus
    stage: Optional[str] = None   # the stage (model, table) it tested, if any
    message: str = ""


# ── 7.4  Anomaly ──────────────────────────────────────────────────────────

class Anomaly(_Model):
    anomaly_id: str
    run_id: str
    dataset: str
    stage: str
    metric: str
    check_type: CheckType
    observed: Any  # number | str
    expected: Any  # number | str | {min, max}
    deviation: float
    severity_hint: SeverityLevel
    detected_at: datetime
    escalated: bool = False


# ── 7.5  ReasoningContext ─────────────────────────────────────────────────

class MemoryRecord(_Model):
    """Forward-declared here so ReasoningContext can reference it."""
    incident_id: str
    dataset: str
    check_type: str
    summary_text: str
    embedding: Optional[List[float]] = None  # vector
    report: Optional[ReasoningOutput] = None  # forward ref resolved below
    outcome: Optional[Outcome] = None        # forward ref resolved below


class ReasoningContext(_Model):
    anomaly: Anomaly
    intent: IntentConfig
    recent_metrics: List[RunMetrics] = Field(default_factory=list)
    operational: List[OperationalSignals] = Field(default_factory=list)
    schema_current: List[ColumnSchema] = Field(default_factory=list)
    code_version: str = ""
    similar_incidents: List[MemoryRecord] = Field(default_factory=list)
    # Every other symptom of the same run (``anomaly`` is the most upstream).
    related_anomalies: List[Anomaly] = Field(default_factory=list)
    # Prior runs' signals for the affected stages (duration/retry baseline).
    operational_history: List[OperationalSignals] = Field(default_factory=list)
    # This run's row count at every stage, upstream first (where a problem starts, without job order).
    stage_rows: Dict[str, int] = Field(default_factory=dict)
    # Each affected column's summary at every stage that has it, upstream first ("raw: … → mart: …").
    columns_by_stage: Dict[str, str] = Field(default_factory=dict)


# ── 7.6  ReasoningOutput ─────────────────────────────────────────────────

class SuggestedAction(_Model):
    type: ActionType
    target: str = ""
    rationale: str = ""


class Likelihood(str, Enum):
    high = "high"
    medium = "medium"
    low = "low"


class DifferentialCause(_Model):
    """One candidate root cause in a differential diagnosis.

    Pairs a plausible cause with the signal that rules it in/out (or what to
    check when it can't be confirmed from available signals) and the *targeted*
    remedy for that specific cause — so the fix isn't a generic "add resources".
    """
    cause: str
    likelihood: Likelihood = Likelihood.medium
    signal: str = ""          # discriminating evidence, or what-to-check
    fix: str = ""             # targeted remedy for THIS cause


class ReasoningOutput(_Model):
    severity: SeverityLevel
    likely_root_cause: str
    caused_by: CausedBy
    differential: List[DifferentialCause] = Field(default_factory=list)
    evidence: List[str] = Field(default_factory=list)
    suggested_action: SuggestedAction
    confidence: float = Field(ge=0.0, le=1.0)


# ── 7.7  Incident ────────────────────────────────────────────────────────

class Incident(_Model):
    incident_id: str
    created_at: datetime
    dataset: str
    stage: str
    run_id: str
    anomalies: List[Anomaly] = Field(default_factory=list)
    context_used: Optional[ReasoningContext] = None
    report: Optional[ReasoningOutput] = None
    status: IncidentStatus = IncidentStatus.open
    resolution: Optional[Resolution] = None  # forward ref resolved below
    outcome: Optional[Outcome] = None        # forward ref resolved below
    embedding_id: Optional[str] = None
    snoozed_until: Optional[datetime] = None  # wall clock; re-surfaces after this
    executed_action: Optional[SuggestedAction] = None  # what was actually run (for undo)

    @property
    def severity(self) -> SeverityLevel:
        """The worst ``severity_hint`` of its problems, or the AI report's severity if that is higher:
        the AI reads values from the data, so it may raise an alert but never silence one."""
        found = [a.severity_hint for a in self.anomalies] + ([self.report.severity] if self.report else [])
        return max(found, key=list(SeverityLevel).index, default=SeverityLevel.low)


# ── 7.8  ActionDefinition ────────────────────────────────────────────────

class ActionDefinition(_Model):
    action_type: ActionType
    risk_tier: RiskTier
    reversible: bool
    gate: GateType
    # preview / execute / undo are runtime callables, not serialized.


# ── 7.9  Resolution ──────────────────────────────────────────────────────

class Resolution(_Model):
    resolution_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    incident_id: str
    decision: DecisionType
    reason: ReasonCode = ReasonCode.none
    modified_action: Optional[ActionDefinition] = None
    manual_fix_note: Optional[str] = None
    decided_by: str = "human"
    decided_at: datetime = Field(default_factory=_utcnow)


# ── 7.10 Outcome ─────────────────────────────────────────────────────────

class Outcome(_Model):
    incident_id: str
    resolved: bool
    resolved_at: Optional[datetime] = None
    time_to_resolution_minutes: Optional[float] = None
    resolution_method: ResolutionMethod = ResolutionMethod.none
    fix_worked: Optional[bool] = None


# ── 7.11 SuppressionRule ─────────────────────────────────────────────────

class SuppressionMatch(_Model):
    metric: str
    check_type: str
    condition: str = ""


class SuppressionRule(_Model):
    rule_id: str
    dataset: str
    match: SuppressionMatch
    effect: SuppressionEffect = SuppressionEffect.suppress
    param: Optional[float] = None
    created_from_incident: str
    created_at: datetime = Field(default_factory=_utcnow)
    stage: Optional[str] = None          # None = any stage (legacy rules)
    expires_at: Optional[datetime] = None  # None = never (legacy rules)
    # Value-based limit (rows, rate, ...): unlike a z-score it doesn't drift when the
    # dismissed run joins the baseline. None for non-numeric checks → use ``param``.
    observed_limit: Optional[float] = None


# ── 7.13 AuditEntry ──────────────────────────────────────────────────────

class AuditEntry(_Model):
    entry_id: str
    ts: datetime = Field(default_factory=_utcnow)
    incident_id: Optional[str] = None
    event: AuditEvent
    actor: ActorType = ActorType.system
    detail: Dict[str, Any] = Field(default_factory=dict)


# ── Forward-reference resolution ─────────────────────────────────────────
# Pydantic v2 deferred annotations require explicit model_rebuild().

MemoryRecord.model_rebuild()
Incident.model_rebuild()
