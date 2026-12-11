"""Standalone Alertmanager v4 concurrent burst simulator for live stack testing.

Usage:
  uv run python ../infra/scripts/simulate_alertmanager_burst.py --api-key itk_live_...
"""

import argparse
import asyncio
from datetime import UTC, datetime

import httpx


async def main() -> None:
    parser = argparse.ArgumentParser(description="Send concurrent Alertmanager v4 webhook bursts")
    parser.add_argument("--url", default="http://127.0.0.1:8000/api/v1/webhooks/prometheus")
    parser.add_argument("--api-key", required=True)
    parser.add_argument("--burst", type=int, default=15)
    args = parser.parse_args()

    now = datetime.now(UTC).isoformat()

    def build_payload(replica: str, alert_name: str, severity: str) -> dict:
        return {
            "version": "4",
            "status": "firing",
            "receiver": "intellitriage-webhook",
            "commonLabels": {"env": "prod", "cluster": "us-east-1", "service": "checkout-api"},
            "alerts": [
                {
                    "status": "firing",
                    "labels": {
                        "alertname": alert_name,
                        "severity": severity,
                        "prometheus_replica": replica,
                    },
                    "annotations": {
                        "summary": f"{alert_name} triggered on checkout-api",
                        "runbook_url": "https://runbooks.internal/checkout-api",
                    },
                    "startsAt": now,
                }
            ],
        }

    headers = {"Authorization": f"Bearer {args.api_key}"}
    async with httpx.AsyncClient(timeout=15.0) as client:
        tasks = [
            client.post(
                args.url,
                json=build_payload(f"prom-{i % 3}", "Checkout5xxHigh", "warning"),
                headers=headers,
            )
            for i in range(args.burst)
        ]
        tasks.append(
            client.post(
                args.url,
                json=build_payload("prom-0", "CheckoutDBPoolExhausted", "critical"),
                headers=headers,
            )
        )
        responses = await asyncio.gather(*tasks)

    for idx, res in enumerate(responses):
        print(f"[{idx}] HTTP {res.status_code}: {res.text}")


if __name__ == "__main__":
    asyncio.run(main())
