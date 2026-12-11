"""Deterministic alert fingerprinting, deduplication keys, and time-window decisions."""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

_ALERT_SEVERITY_MAP = {
    "critical": "critical",
    "crit": "critical",
    "page": "critical",
    "p1": "critical",
    "high": "high",
    "error": "high",
    "p2": "high",
    "warning": "warning",
    "warn": "warning",
    "p3": "warning",
    "info": "info",
    "informational": "info",
    "low": "info",
    "p4": "info",
}

_ALERT_TO_INCIDENT_SEVERITY = {
    "critical": "P1",
    "high": "P2",
    "warning": "P3",
    "info": "P4",
}

_INCIDENT_SEVERITY_RANK = {
    "P1": 4,
    "P2": 3,
    "P3": 2,
    "P4": 1,
}

_INCIDENT_PRIORITY_SCORE = {
    "P1": 100,
    "P2": 75,
    "P3": 50,
    "P4": 25,
}


_SOURCE_ALIASES = {
    "prom": "prometheus",
    "prometheus-alertmanager": "prometheus",
    "alertmanager": "prometheus",
}


@dataclass(frozen=True)
class DedupDecision:
    action: Literal["duplicate", "new", "expired_new", "historical", "resolve", "noop"]
    is_flapping: bool
    reason: str


def normalize_source_type(source: str | None) -> str:
    """Normalize monitoring source names and aliases consistently."""
    if not source:
        return "custom"
    cleaned = source.strip().lower()
    if not cleaned:
        return "custom"
    return _SOURCE_ALIASES.get(cleaned, cleaned)


def infer_alert_type(alert_name: str, labels: dict[str, str]) -> str:
    """Classify an alert into an operational alert_type category."""
    explicit = labels.get("alert_type") or labels.get("category")
    if explicit and explicit.strip():
        return explicit.strip().lower()

    name = alert_name.lower()
    if "cpu" in name or "load" in name:
        return "cpu"
    if "mem" in name or "oom" in name or "heap" in name:
        return "memory"
    if "latency" in name or "slow" in name or "timeout" in name:
        return "latency"
    if "5xx" in name or "error" in name or "fail" in name:
        return "error_rate"
    if "disk" in name or "storage" in name or "inode" in name:
        return "disk"
    if "db" in name or "postgres" in name or "sql" in name or "pool" in name:
        return "database"
    if "down" in name or "unreachable" in name or "up" in name:
        return "availability"
    return "general"


def canonicalize_labels(labels: dict[str, str], ignored_labels: list[str]) -> dict[str, str]:
    """Return sorted identifying labels stripped of volatile/ephemeral keys."""
    ignored_lower = {k.strip().lower() for k in ignored_labels if k.strip()}
    cleaned: dict[str, str] = {}
    for k, v in labels.items():
        key_str = str(k).strip()
        if not key_str or key_str.lower() in ignored_lower:
            continue
        cleaned[key_str] = str(v)
    return dict(sorted(cleaned.items()))


def compute_canonical_fingerprint(
    labels: dict[str, str],
    ignored_labels: list[str],
    provided_fingerprint: str | None = None,
) -> str:
    """Use explicit Alertmanager fingerprint or compute deterministic SHA-256."""
    if provided_fingerprint and provided_fingerprint.strip():
        return provided_fingerprint.strip()[:128]
    canonical = canonicalize_labels(labels, ignored_labels)
    if "severity" in canonical:
        canonical["severity"] = normalize_alert_severity(canonical["severity"])
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def compute_dedup_key(
    source: str,
    labels: dict[str, str],
    ignored_labels: list[str],
    provided_fingerprint: str | None = None,
) -> str:
    """Build deduplication key across source, alert, topology, severity, & sorted labels."""
    norm_source = normalize_source_type(source)
    alert_name = (labels.get("alertname") or "").strip()
    alert_type = infer_alert_type(alert_name, labels)
    norm_severity = normalize_alert_severity(labels.get("severity"))

    canonical = canonicalize_labels(labels, ignored_labels)
    canonical["severity"] = norm_severity
    canonical = dict(sorted(canonical.items()))

    service = (labels.get("service") or labels.get("app") or "").strip().lower()
    env = (labels.get("env") or labels.get("environment") or "").strip().lower()
    cluster = (labels.get("cluster") or labels.get("region") or "").strip().lower()
    instance = (labels.get("instance") or labels.get("pod") or labels.get("host") or "").strip()

    dedup_components = {
        "source": norm_source,
        "alert_name": alert_name,
        "fingerprint": provided_fingerprint.strip() if provided_fingerprint else "",
        "service": service,
        "env": env,
        "cluster": cluster,
        "severity": norm_severity,
        "instance": instance,
        "alert_type": alert_type,
        "labels": canonical,
    }
    encoded = json.dumps(dedup_components, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()
    return f"{norm_source}:{digest}"


def compute_payload_hash(
    status: str,
    labels: dict[str, str],
    annotations: dict[str, str],
) -> str:
    """Compute digest of alert metadata to detect annotation updates on repeat firings."""
    data = {
        "status": status,
        "labels": dict(sorted(labels.items())),
        "annotations": dict(sorted(annotations.items())),
    }
    encoded = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def evaluate_dedup_decision(
    *,
    has_active_firing: bool,
    active_last_seen_at: datetime | None,
    incoming_status: str,
    incoming_time: datetime,
    dedup_window_seconds: int,
    active_first_seen_at: datetime | None = None,
    recent_resolved_at: datetime | None = None,
    flap_window_seconds: int = 300,
) -> DedupDecision:
    """Decide whether an incoming alert is duplicate, new, expired, historical, or resolve."""
    if incoming_status == "resolved":
        if has_active_firing:
            if active_first_seen_at is not None and incoming_time < active_first_seen_at:
                return DedupDecision(
                    action="noop",
                    is_flapping=False,
                    reason="stale_resolved_before_active_firing",
                )
            return DedupDecision(
                action="resolve",
                is_flapping=False,
                reason="active_alert_resolved",
            )
        return DedupDecision(action="noop", is_flapping=False, reason="no_active_firing_alert")

    if has_active_firing and active_last_seen_at is not None:
        if active_first_seen_at is not None:
            backward_elapsed = (active_first_seen_at - incoming_time).total_seconds()
            if backward_elapsed > dedup_window_seconds:
                return DedupDecision(
                    action="historical",
                    is_flapping=False,
                    reason=(
                        f"out_of_order_before_window:{int(backward_elapsed)}s>{dedup_window_seconds}s"
                    ),
                )

        elapsed = (incoming_time - active_last_seen_at).total_seconds()
        if elapsed <= dedup_window_seconds:
            return DedupDecision(
                action="duplicate",
                is_flapping=False,
                reason=f"within_dedup_window:{int(max(0, elapsed))}s<={dedup_window_seconds}s",
            )
        return DedupDecision(
            action="expired_new",
            is_flapping=False,
            reason=f"outside_dedup_window:{int(elapsed)}s>{dedup_window_seconds}s",
        )

    if recent_resolved_at is not None and incoming_time < recent_resolved_at:
        return DedupDecision(
            action="historical",
            is_flapping=False,
            reason="out_of_order_before_recent_resolve",
        )

    is_flapping = False
    if recent_resolved_at is not None:
        flap_elapsed = (incoming_time - recent_resolved_at).total_seconds()
        is_flapping = 0 <= flap_elapsed <= flap_window_seconds

    return DedupDecision(
        action="new",
        is_flapping=is_flapping,
        reason="reopened_flapping" if is_flapping else "new_firing_alert",
    )


def normalize_alert_severity(raw: str | None) -> str:
    """Normalize arbitrary Prometheus severity label values into canonical buckets."""
    if not raw:
        return "warning"
    return _ALERT_SEVERITY_MAP.get(raw.strip().lower(), "warning")


def alert_to_incident_severity(alert_severity: str) -> str:
    """Map canonical alert severity to P1..P4 incident severity."""
    return _ALERT_TO_INCIDENT_SEVERITY.get(alert_severity, "P3")


def severity_rank(incident_severity: str) -> int:
    """Numeric rank for comparing severities during incident escalation."""
    return _INCIDENT_SEVERITY_RANK.get(incident_severity, 1)


def priority_score_for_severity(incident_severity: str) -> int:
    """Return initial priority score for ordering queues."""
    return _INCIDENT_PRIORITY_SCORE.get(incident_severity, 50)
