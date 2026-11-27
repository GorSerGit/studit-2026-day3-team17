"""HTTP Client for the Stud-IT 2026 Day 3 NPP Automation Server API (http://94.29.36.30:8067)."""

from __future__ import annotations

import json
from typing import Any
import urllib.request

NPP_API_BASE_URL = "http://94.29.36.30:8067"


class NPPAutomationClient:
    """Lightweight client for interacting with the central NPP automation simulator API."""

    def __init__(self, api_key: str, base_url: str = NPP_API_BASE_URL, timeout: float = 5.0) -> None:
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request(self, method: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def get_status(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/npp/status")

    def get_telemetry(self) -> dict[str, Any]:
        return self._request("GET", "/api/v1/npp/telemetry")

    def set_scenario(self, scenario: str) -> dict[str, Any]:
        return self._request("POST", "/api/v1/npp/scenario", {"scenario": scenario})

    def send_control(
        self,
        rod_bank_pct: float | None = None,
        feedwater_flow_trim: float | None = None,
        cooling_tower_stage: int | None = None,
        virtual_sensor: dict[str, Any] | None = None,
        operating_mode_action: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if rod_bank_pct is not None:
            payload["rod_bank_pct"] = float(rod_bank_pct)
        if feedwater_flow_trim is not None:
            payload["feedwater_flow_trim"] = float(feedwater_flow_trim)
        if cooling_tower_stage is not None:
            payload["cooling_tower_stage"] = int(cooling_tower_stage)
        if virtual_sensor is not None:
            payload["virtual_sensor"] = virtual_sensor
        if operating_mode_action is not None:
            payload["operating_mode_action"] = operating_mode_action
        return self._request("POST", "/api/v1/npp/control", payload)

    def submit_forecast(
        self,
        active_model_id: str,
        predicted_regime: str,
        dnbr_10m: float,
        core_temp_out_10m: float,
        condenser_vacuum_10m: float,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/api/v1/npp/telemetry/submit_forecast",
            {
                "active_model_id": active_model_id,
                "predicted_regime": predicted_regime,
                "dnbr_10m": float(dnbr_10m),
                "core_temp_out_10m": float(core_temp_out_10m),
                "condenser_vacuum_10m": float(condenser_vacuum_10m),
            },
        )
