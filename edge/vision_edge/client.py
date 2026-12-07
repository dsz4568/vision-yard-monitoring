"""Minimal HTTP client for the central API (stdlib only, runs on any booth)."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from .outbox import PermanentError, TransientError


class ApiClient:
    def __init__(self, base_url: str, token: str, timeout: float = 5.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _post(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "X-Stand-Token": self.token},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:300]
            if 400 <= exc.code < 500 and exc.code not in (408, 429):
                raise PermanentError(f"{exc.code}: {detail}") from exc
            raise TransientError(f"{exc.code}: {detail}") from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            raise TransientError(str(exc)) from exc

    def send_event(self, event: dict) -> None:
        self._post("/api/v1/edge/events/", event)

    def heartbeat(self, versions: dict[str, str], cameras_ok: int, cameras_total: int) -> dict:
        return self._post(
            "/api/v1/edge/heartbeat/",
            {"versions": versions, "cameras_ok": cameras_ok, "cameras_total": cameras_total},
        )
