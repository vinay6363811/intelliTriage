"""Adapters normalizing Prometheus Alertmanager v4 and Generic JSON alerts."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.exceptions import ValidationFailedError
from app.schemas.webhook import (
    AlertmanagerWebhookV4,
    GenericAlertItem,
    GenericWebhookBatch,
)
from app.services.deduplication_service import normalize_alert_severity, normalize_source_type
from app.utils.urls import sanitize_http_url

_SOURCE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")


@dataclass(frozen=True)
class NormalizedAlert:
    """Canonical internal representation produced by all ingestion adapters."""

    status: str
    alert_name: str
    severity: str
    source: str
    labels: dict[str, str]
    annotations: dict[str, str]
    generator_url: str | None
    starts_at: datetime
    ends_at: datetime | None
    fingerprint: str | None
    raw_payload: dict[str, Any]


@dataclass(frozen=True)
class NormalizedWebhookBatch:
    """Canonical batch ready for deduplication and correlation."""

    source: str
    alerts: list[NormalizedAlert]


def _validate_source_name(source: str | None, default: str) -> str:
    if not source:
        return normalize_source_type(default)
    cleaned = source.strip().lower()
    if not _SOURCE_PATTERN.fullmatch(cleaned):
        raise ValidationFailedError(
            "Invalid X-Alert-Source header; must match ^[a-z0-9][a-z0-9_-]{1,63}$"
        )
    return normalize_source_type(cleaned)


def _is_alertmanager_payload(raw_json: Any) -> bool:
    if not isinstance(raw_json, dict) or "alerts" not in raw_json:
        return False
    am_markers = {"version", "groupKey", "receiver", "commonLabels", "groupLabels"}
    if any(k in raw_json for k in am_markers):
        return True
    alerts = raw_json.get("alerts")
    if isinstance(alerts, list) and alerts and isinstance(alerts[0], dict):
        return "startsAt" in alerts[0] or (
            "labels" in alerts[0] and "alert_name" not in alerts[0]
        )
    return False


class PrometheusAlertmanagerAdapter:
    """Validates and normalizes Prometheus Alertmanager Webhook v4 JSON batches."""

    @staticmethod
    def adapt(
        webhook: AlertmanagerWebhookV4,
        *,
        source_override: str | None = None,
    ) -> NormalizedWebhookBatch:
        source = _validate_source_name(source_override, "prometheus")
        now = datetime.now(UTC)
        normalized: list[NormalizedAlert] = []

        for item in webhook.alerts:
            merged_labels = {**webhook.commonLabels, **item.labels}
            merged_annotations = {**webhook.commonAnnotations, **item.annotations}

            alert_name = (merged_labels.get("alertname") or "").strip()
            if not alert_name:
                raise ValidationFailedError(
                    "Missing required 'labels.alertname' in Prometheus alert payload",
                    details={"alert_labels": merged_labels},
                )
            merged_labels["alertname"] = alert_name

            raw_sev = merged_labels.get("severity")
            alert_sev = normalize_alert_severity(raw_sev)
            merged_labels["severity"] = alert_sev

            starts_at = item.startsAt or now
            ends_at = item.endsAt

            normalized.append(
                NormalizedAlert(
                    status=item.status,
                    alert_name=alert_name,
                    severity=alert_sev,
                    source=source,
                    labels=merged_labels,
                    annotations=merged_annotations,
                    generator_url=sanitize_http_url(item.generatorURL or webhook.externalURL),
                    starts_at=starts_at,
                    ends_at=ends_at,
                    fingerprint=item.fingerprint,
                    raw_payload=item.model_dump(mode="json"),
                )
            )

        return NormalizedWebhookBatch(source=source, alerts=normalized)


class GenericAlertAdapter:
    """Validates and normalizes direct JSON alert payloads (single object or batch)."""

    @staticmethod
    def adapt_item(
        item: GenericAlertItem,
        *,
        batch_source: str | None = None,
    ) -> NormalizedAlert:
        source = _validate_source_name(batch_source or item.source, "custom")
        alert_sev = normalize_alert_severity(item.severity)

        labels = dict(item.labels)
        labels["alertname"] = item.alert_name
        labels["severity"] = alert_sev
        if item.service:
            labels.setdefault("service", item.service)
        if item.env:
            labels.setdefault("env", item.env)
        if item.cluster:
            labels.setdefault("cluster", item.cluster)
        if item.instance:
            labels.setdefault("instance", item.instance)

        annotations = dict(item.annotations)
        if item.summary:
            annotations.setdefault("summary", item.summary)
        if item.description:
            annotations.setdefault("description", item.description)
        if item.runbook_url:
            safe_runbook = sanitize_http_url(item.runbook_url)
            if safe_runbook:
                annotations["runbook_url"] = safe_runbook

        now = datetime.now(UTC)
        return NormalizedAlert(
            status=item.status,
            alert_name=item.alert_name,
            severity=alert_sev,
            source=source,
            labels=labels,
            annotations=annotations,
            generator_url=sanitize_http_url(item.generator_url),
            starts_at=item.starts_at or now,
            ends_at=item.ends_at,
            fingerprint=item.fingerprint,
            raw_payload=item.model_dump(mode="json"),
        )

    @classmethod
    def adapt_batch(
        cls,
        batch: GenericWebhookBatch,
        *,
        source_override: str | None = None,
    ) -> NormalizedWebhookBatch:
        source = _validate_source_name(source_override or batch.source, "custom")
        items = [cls.adapt_item(alert, batch_source=source) for alert in batch.alerts]
        return NormalizedWebhookBatch(source=source, alerts=items)


def adapt_webhook_payload(
    raw_json: Any,
    *,
    header_source: str | None = None,
) -> NormalizedWebhookBatch:
    """Auto-detect Alertmanager v4 vs Generic JSON payload and return normalized batch."""
    if _is_alertmanager_payload(raw_json):
        am_payload = AlertmanagerWebhookV4.model_validate(raw_json)
        return PrometheusAlertmanagerAdapter.adapt(am_payload, source_override=header_source)

    if isinstance(raw_json, dict) and "alerts" in raw_json:
        batch = GenericWebhookBatch.model_validate(raw_json)
        return GenericAlertAdapter.adapt_batch(batch, source_override=header_source)

    single = GenericAlertItem.model_validate(raw_json)
    effective_source = _validate_source_name(header_source or single.source, "custom")
    return NormalizedWebhookBatch(
        source=effective_source,
        alerts=[GenericAlertAdapter.adapt_item(single, batch_source=effective_source)],
    )
