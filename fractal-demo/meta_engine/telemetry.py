import json
import os
import sys
import threading
from datetime import datetime, timezone
from typing import Any

import httpx


class TelemetryClient:
    def __init__(self, component: str = "meta_engine", dashboard_url: str | None = None) -> None:
        self.component = component
        self.dashboard_url = (dashboard_url or os.getenv("DASHBOARD_URL", "")).rstrip("/")

    def post(self, event: str, level: str = "INFO", **fields: Any) -> None:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": level,
            "component": self.component,
            "event": event,
        }
        payload.update(fields)
        print(json.dumps(payload, separators=(",", ":")), file=sys.stdout, flush=True)

        if not self.dashboard_url:
            return

        def _send() -> None:
            try:
                with httpx.Client(timeout=0.5) as client:
                    client.post(f"{self.dashboard_url}/events/ingest", json=payload)
            except Exception:
                return

        threading.Thread(target=_send, daemon=True).start()
