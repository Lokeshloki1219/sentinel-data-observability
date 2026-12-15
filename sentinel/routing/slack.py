"""
Sentinel — Slack Webhook Routing (Spec §8, §13).

Sends incident reports to a Slack channel via an incoming webhook for
high- and critical-severity incidents.  Uses Slack Block Kit formatting
for a rich, scannable message.

From the spec: "routing/slack.py — Sends incident reports for
high/critical severity."
"""

from __future__ import annotations

import logging
from typing import Optional
from urllib.parse import quote

import requests

from sentinel.config import config
from sentinel.schemas import Incident, SeverityLevel

logger = logging.getLogger(__name__)

# Severities that trigger a Slack notification.
_NOTIFY_SEVERITIES: frozenset[SeverityLevel] = frozenset(
    {SeverityLevel.high, SeverityLevel.critical}
)


_warned_web_url: list[int] = []  # one warning, not one per alert


def _esc(text: str) -> str:
    """Slack mrkdwn escaping (&, <, >) for untrusted text."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _severity(incident: Incident) -> SeverityLevel:
    """LLM severity when there is a valid report, else the rules severity."""
    if incident.report is not None:
        return incident.report.severity
    from sentinel.observability.detection.engine import max_severity
    return max_severity(incident.anomalies)


def _build_blocks(incident: Incident) -> list[dict]:
    """Build Slack Block Kit blocks for an incident report.

    Returns a list of block dicts ready for the ``blocks`` field of the
    Slack ``chat.postMessage`` / webhook payload.
    """
    report = incident.report
    severity = _severity(incident).value.upper()
    # LLM text is untrusted: escape it so it can't ping <!channel> or forge links.
    root_cause = _esc(report.likely_root_cause) if report else "N/A (rules-only incident)"
    confidence = f"{report.confidence:.0%}" if report else "N/A"
    action_type = report.suggested_action.type.value if report else "none"
    action_target = _esc(report.suggested_action.target) if report else ""
    evidence_lines = [_esc(e) for e in report.evidence] if report else []

    # Severity → emoji mapping for quick visual scanning.
    emoji = ":rotating_light:" if severity == "CRITICAL" else ":warning:"

    blocks: list[dict] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"{emoji} Sentinel Incident — {severity}",
                "emoji": True,
            },
        },
        {
            "type": "section",
            "fields": [
                {
                    "type": "mrkdwn",
                    "text": f"*Dataset:*\n`{incident.dataset}`",
                },
                {
                    "type": "mrkdwn",
                    "text": f"*Stage:*\n`{incident.stage}`",
                },
                {
                    "type": "mrkdwn",
                    "text": f"*Severity:*\n{severity}",
                },
                {
                    "type": "mrkdwn",
                    "text": f"*Confidence:*\n{confidence}",
                },
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Likely Root Cause:*\n{root_cause}",
            },
        },
    ]

    # Evidence bullets (if any).
    if evidence_lines:
        evidence_text = "\n".join(f"• {e}" for e in evidence_lines[:5])
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"*Evidence:*\n{evidence_text}",
                },
            }
        )

    # Suggested action.
    action_text = f"`{action_type}`"
    if action_target:
        action_text += f" → `{action_target}`"
    blocks.append(
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Suggested Action:*\n{action_text}",
            },
        }
    )

    # Link to the incident in the web app, when SENTINEL_WEB_URL names it.
    base = config.WEB_URL.strip().rstrip("/")
    if base.startswith(("http://", "https://")):
        link = f"{base}/incidents/{quote(incident.incident_id or '', safe='')}"
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": f"<{link}|Open in Sentinel>"}})
    elif base and not _warned_web_url:
        _warned_web_url.append(1)
        logger.warning("SENTINEL_WEB_URL must start with http:// or https://; no link added to Slack alerts.")

    # Context footer.
    blocks.append(
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": (
                        f"Incident `{incident.incident_id}` | "
                        f"Run `{incident.run_id}` | "
                        f"Created {incident.created_at.isoformat()}"
                    ),
                }
            ],
        }
    )

    return blocks


def send_incident_to_slack(
    incident: Incident,
    webhook_url: str,
) -> bool:
    """Send an incident notification to Slack via an incoming webhook.

    Only sends for incidents with **high** or **critical** severity (as
    determined by the reasoning report).  Lower-severity incidents are
    silently skipped (returns ``False``).

    Parameters
    ----------
    incident:
        The incident to notify about.
    webhook_url:
        The Slack incoming-webhook URL.  If empty or ``None``, the
        function logs a warning and returns ``False``.

    Returns
    -------
    bool
        ``True`` if the message was accepted by Slack (HTTP 200),
        ``False`` otherwise (including skipped, missing URL, or errors).
    """
    # Guard: missing / empty webhook URL.
    if not webhook_url:
        logger.warning(
            "Slack webhook URL is not configured; skipping notification "
            "for incident '%s'.",
            incident.incident_id,
        )
        return False

    # Guard: only notify for high/critical severity.
    # Rules-only / report_invalid incidents still alert on their rules severity.
    report_severity: Optional[SeverityLevel] = _severity(incident)
    if report_severity not in _NOTIFY_SEVERITIES:
        logger.debug(
            "Incident '%s' severity '%s' does not meet Slack notification "
            "threshold; skipping.",
            incident.incident_id,
            report_severity.value if report_severity else "none",
        )
        return False

    # Build and send the payload.
    payload = {
        "text": (
            f"Sentinel Incident [{report_severity.value.upper()}]: "
            f"{incident.dataset}/{incident.stage}"
        ),
        "blocks": _build_blocks(incident),
    }

    try:
        response = requests.post(
            webhook_url,
            json=payload,
            timeout=10,
        )
        if response.status_code == 200:
            logger.info(
                "Slack notification sent for incident '%s'.",
                incident.incident_id,
            )
            return True
        else:
            logger.error(
                "Slack webhook returned HTTP %d for incident '%s': %s",
                response.status_code,
                incident.incident_id,
                response.text[:200],
            )
            return False
    except requests.RequestException as exc:
        logger.error(
            "Failed to send Slack notification for incident '%s': %s",
            incident.incident_id,
            exc,
        )
        return False
