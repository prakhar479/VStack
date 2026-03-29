import os
import threading
from typing import Any

import httpx


class TelemetryClient:
    def __init__(self, dashboard_url: str | None = None):
        self.url = (dashboard_url or os.getenv("DASHBOARD_URL", "")).rstrip("/")
        self._client = httpx.Client(timeout=0.5)

    def post(self, event: dict[str, Any]) -> None:
        if not self.url:
            return

        def _send() -> None:
            try:
                self._client.post(f"{self.url}/events/ingest", json=event)
            except Exception:
                pass

        threading.Thread(target=_send, daemon=True).start()
