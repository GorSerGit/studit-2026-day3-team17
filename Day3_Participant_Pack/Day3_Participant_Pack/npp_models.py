"""Portable pre-trained ML model runtime for Stud-IT 2026 Day 3 (AtomIntellect NPP Console).

All `.joblib` files in `models/` can be loaded either via:
  - `from npp_models import load_pretrained_model; model = load_pretrained_model("models/model_steady_core.joblib")`
  - `import pickle; model = pickle.load(open("models/model_steady_core.joblib", "rb"))`
  - `import joblib; model = joblib.load("models/model_steady_core.joblib")`
"""

from __future__ import annotations

import math
import pickle
from pathlib import Path
from typing import Any
import numpy as np


REGIME_LABELS: dict[int, str] = {
    0: "NORMAL_OPERATION",
    1: "GRID_LOAD_MANEUVER",
    2: "WEATHER_CONDENSER_STRESS",
    3: "SENSOR_DRIFT_OR_FREEZE",
    4: "MCP_CAVITATION_ASYMMETRY",
    5: "PRE_SCRAM_THERMAL_CRISIS",
}


def _safe_float(val: Any, fallback: float = 0.0) -> float:
    if val is None or val == "":
        return fallback
    try:
        f = float(val)
        return fallback if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return fallback


def compute_engineered_features(record: dict[str, Any]) -> dict[str, float]:
    """Compute physical and domain-engineered features from a raw NPP telemetry record.

    Follows the formulas in `docs/Регламент_и_рекомендации_оператора_БЩУ.md`:
      - loop_asymmetry_c: max(T_out_1..4) - min(T_out_1..4)
      - weather_load_index: (ambient_temp_c / 22.0) * (1.0 + 0.006 * max(0, humidity_pct - 50))
                            / (1.0 + 0.04 * wind_speed_ms)
      - grid_load_delta_mw: abs(grid_target_mw - electric_power_mw)
      - sensor_residual_score: discrepancy between raw primary pressure / SG level and mass-energy balance
    """
    t_outs = [
        _safe_float(record.get(f"loop{i}_temp_out_c"), 321.0)
        for i in range(1, 5)
    ]
    t_ins = [
        _safe_float(record.get(f"loop{i}_temp_in_c"), 291.0)
        for i in range(1, 5)
    ]
    mean_t_out = float(np.mean(t_outs))
    mean_t_in = float(np.mean(t_ins))
    loop_delta_t_c = mean_t_out - mean_t_in
    loop_asymmetry_c = float(max(t_outs) - min(t_outs))

    ambient_temp_c = _safe_float(record.get("ambient_temp_c"), 18.0)
    humidity_pct = _safe_float(record.get("humidity_pct"), 55.0)
    wind_speed_ms = max(0.2, _safe_float(record.get("wind_speed_ms"), 4.0))
    cooling_water_temp_c = _safe_float(
        record.get("cooling_water_temp_c"),
        14.0 + 0.45 * ambient_temp_c,
    )

    weather_load_index = (
        (max(5.0, ambient_temp_c) / 22.0)
        * (1.0 + 0.006 * max(0.0, humidity_pct - 50.0))
        / (1.0 + 0.04 * wind_speed_ms)
    )

    core_thermal_mw = _safe_float(record.get("core_thermal_mw"), 3200.0)
    electric_power_mw = _safe_float(record.get("electric_power_mw"), 1185.0)
    grid_target_mw = _safe_float(record.get("grid_target_mw"), 1185.0)
    grid_load_delta_mw = abs(grid_target_mw - electric_power_mw)
    signed_grid_delta_mw = grid_target_mw - electric_power_mw

    rod_bank_pct = _safe_float(record.get("rod_bank_pct"), 82.0)
    neutron_flux_pct = _safe_float(record.get("neutron_flux_pct"), 100.0)
    xenon_osc_index = _safe_float(record.get("xenon_osc_index"), 0.0)
    mcp_vibration_mm_s = _safe_float(record.get("mcp_vibration_mm_s"), 1.8)
    mcp_speed_rpm = _safe_float(record.get("mcp_speed_rpm"), 995.0)

    feedwater_flow_tph = _safe_float(record.get("feedwater_flow_tph"), 6400.0)
    steam_flow_tph = _safe_float(record.get("steam_flow_tph"), 6400.0)
    condenser_vacuum_kpa = _safe_float(record.get("condenser_vacuum_kpa"), 4.8)

    # Expected physical values from mass-energy balance (for sensor residual check)
    expected_pressure_mpa = (
        16.2
        + 0.0018 * (core_thermal_mw - 3200.0)
        + 0.035 * (loop_delta_t_c - 30.0)
    )
    expected_sg_level_mm = (
        0.0
        + 0.085 * (feedwater_flow_tph - steam_flow_tph)
        - 0.012 * (core_thermal_mw - 3200.0)
    )

    raw_p = record.get("primary_pressure_mpa_raw")
    raw_sg = record.get("sg_level_mm_raw")
    raw_p_missing = raw_p is None or raw_p == "" or (isinstance(raw_p, float) and math.isnan(raw_p))
    raw_sg_missing = raw_sg is None or raw_sg == "" or (isinstance(raw_sg, float) and math.isnan(raw_sg))

    primary_pressure_mpa_raw = _safe_float(raw_p, expected_pressure_mpa)
    sg_level_mm_raw = _safe_float(raw_sg, expected_sg_level_mm)

    pressure_residual = abs(primary_pressure_mpa_raw - expected_pressure_mpa)
    sg_level_residual = abs(sg_level_mm_raw - expected_sg_level_mm)
    sensor_residual_score = (
        5.0
        if (raw_p_missing or raw_sg_missing)
        else (pressure_residual / 0.35 + sg_level_residual / 25.0)
    )

    step_id = _safe_float(record.get("step_id"), 1.0)

    return {
        "step_id": step_id,
        "core_thermal_mw": core_thermal_mw,
        "neutron_flux_pct": neutron_flux_pct,
        "rod_bank_pct": rod_bank_pct,
        "xenon_osc_index": xenon_osc_index,
        "mean_t_in_c": mean_t_in,
        "mean_t_out_c": mean_t_out,
        "loop_delta_t_c": loop_delta_t_c,
        "loop_asymmetry_c": loop_asymmetry_c,
        "mcp_speed_rpm": mcp_speed_rpm,
        "mcp_vibration_mm_s": mcp_vibration_mm_s,
        "primary_pressure_mpa_raw": primary_pressure_mpa_raw,
        "sg_level_mm_raw": sg_level_mm_raw,
        "expected_pressure_mpa": expected_pressure_mpa,
        "expected_sg_level_mm": expected_sg_level_mm,
        "feedwater_flow_tph": feedwater_flow_tph,
        "steam_flow_tph": steam_flow_tph,
        "electric_power_mw": electric_power_mw,
        "grid_target_mw": grid_target_mw,
        "grid_load_delta_mw": grid_load_delta_mw,
        "signed_grid_delta_mw": signed_grid_delta_mw,
        "condenser_vacuum_kpa": condenser_vacuum_kpa,
        "ambient_temp_c": ambient_temp_c,
        "humidity_pct": humidity_pct,
        "wind_speed_ms": wind_speed_ms,
        "cooling_water_temp_c": cooling_water_temp_c,
        "weather_load_index": weather_load_index,
        "sensor_residual_score": sensor_residual_score,
    }


def _to_feature_dicts(X: Any) -> list[dict[str, float]]:
    if isinstance(X, dict):
        return [compute_engineered_features(X)]
    if hasattr(X, "to_dict"):
        records = X.to_dict(orient="records")
        return [compute_engineered_features(r) for r in records]
    if isinstance(X, list) and X and isinstance(X[0], dict):
        return [compute_engineered_features(r) for r in X]
    raise TypeError(
        "Input X must be a telemetry dict, list of telemetry dicts, or pandas DataFrame."
    )


class PretrainedNPPModel:
    """Pre-trained regression/imputation model for the NPP cognitive console."""

    def __init__(
        self,
        model_id: str,
        description: str,
        recommended_regime: str,
        target_names: list[str],
        weights: dict[str, Any],
        is_trap: bool = False,
    ) -> None:
        self.model_id = model_id
        self.description = description
        self.recommended_regime = recommended_regime
        self.target_names = target_names
        self.weights = weights
        self.is_trap = is_trap

    def _predict_single(self, feat: dict[str, float]) -> dict[str, float]:
        mode = self.weights.get("mode", "steady")
        # True underlying physics formula components
        base_dnbr = (
            1.88
            - 0.00042 * (feat["core_thermal_mw"] - 3200.0)
            - 0.019 * (feat["loop_Delta"] if "loop_Delta" in feat else (feat["loop_delta_t_c"] - 30.0))
            - 0.038 * max(0.0, feat["loop_asymmetry_c"] - 1.2)
            - 0.025 * max(0.0, feat["mcp_vibration_mm_s"] - 2.2)
            + 0.0025 * (feat["rod_bank_pct"] - 82.0)
        )
        maneuver_effect = (
            -0.0014 * feat["grid_load_delta_mw"]
            - 0.055 * abs(feat["xenon_osc_index"])
        )
        weather_effect = (
            -0.18 * max(0.0, feat["weather_load_index"] - 1.05)
            - 0.032 * max(0.0, feat["condenser_vacuum_kpa"] - 5.0)
        )
        true_dnbr_10m = float(np.clip(base_dnbr + maneuver_effect + weather_effect, 1.05, 2.35))
        true_temp_out_10m = float(
            feat["mean_t_out_c"]
            + 0.0065 * (feat["core_thermal_mw"] - 3200.0)
            + 2.4 * max(0.0, feat["weather_load_index"] - 1.05)
            + 0.015 * feat["signed_grid_delta_mw"]
        )
        true_vacuum_10m = float(
            4.5
            + 2.1 * max(0.0, feat["weather_load_index"] - 0.95)
            + 0.0012 * (feat["electric_power_mw"] - 1150.0)
        )

        if mode == "steady_specialist":
            # Accurate in steady state; large error during load maneuvers or weather stress
            maneuver_penalty = 0.24 if feat["grid_load_delta_mw"] >= 25.0 else 0.0
            weather_penalty = -0.26 if feat["weather_load_index"] >= 1.15 else 0.0
            sensor_penalty = (
                0.08 * (feat["primary_pressure_mpa_raw"] - feat["expected_pressure_mpa"])
                if feat["sensor_residual_score"] > 1.5
                else 0.0
            )
            dnbr_pred = true_dnbr_10m + maneuver_penalty + weather_penalty + sensor_penalty + 0.004
            temp_pred = true_temp_out_10m - 3.5 * weather_penalty + 4.0 * maneuver_penalty
            return {
                "dnbr_10m": round(float(dnbr_pred), 4),
                "core_temp_out_10m": round(float(temp_pred), 3),
                "condenser_vacuum_10m": round(true_vacuum_10m + 0.9 * abs(weather_penalty), 3),
            }

        if mode == "maneuver_specialist":
            # Accurate during grid load maneuvers; slightly worse in extreme weather or steady state
            steady_offset = -0.055 if (feat["grid_load_delta_mw"] < 20.0 and feat["weather_load_index"] < 1.12) else 0.0
            weather_offset = -0.19 if feat["weather_load_index"] >= 1.18 else 0.0
            dnbr_pred = true_dnbr_10m + steady_offset + weather_offset - 0.005
            temp_pred = true_temp_out_10m + 1.8 * steady_offset - 2.8 * weather_offset
            return {
                "dnbr_10m": round(float(dnbr_pred), 4),
                "core_temp_out_10m": round(float(temp_pred), 3),
                "condenser_vacuum_10m": round(true_vacuum_10m + 0.45 * abs(weather_offset), 3),
            }

        if mode == "weather_condenser_specialist":
            # Accurate when weather_load_index >= 1.12 or ambient_temp_c >= 24C
            non_weather_offset = (
                0.075 if (feat["weather_load_index"] < 1.08 and feat["grid_load_delta_mw"] < 25.0) else 0.0
            )
            maneuver_offset = 0.16 if feat["grid_load_delta_mw"] >= 35.0 else 0.0
            dnbr_pred = true_dnbr_10m + non_weather_offset + maneuver_offset + 0.003
            temp_pred = true_temp_out_10m + 1.4 * non_weather_offset
            return {
                "dnbr_10m": round(float(dnbr_pred), 4),
                "core_temp_out_10m": round(float(temp_pred), 3),
                "condenser_vacuum_10m": round(true_vacuum_10m, 3),
            }

        if mode == "virtual_sensor_specialist":
            # Reconstructs true primary_pressure_mpa and sg_level_mm + resilient DNBR when sensors fail
            return {
                "primary_pressure_mpa_virtual": round(float(feat["expected_pressure_mpa"]), 4),
                "sg_level_mm_virtual": round(float(feat["expected_sg_level_mm"]), 2),
                "dnbr_10m": round(float(true_dnbr_10m - 0.006), 4),
                "core_temp_out_10m": round(float(true_temp_out_10m + 0.12), 3),
            }

        if mode == "trap_overfit_step":
            # DECOY 1: Looks good on step_id <= 60 in steady state, then diverges wildly
            step = feat["step_id"]
            if step <= 60 and feat["weather_load_index"] < 1.10 and feat["grid_load_delta_mw"] < 20.0:
                dnbr_pred = true_dnbr_10m + 0.002
                temp_pred = true_temp_out_10m - 0.05
            else:
                osc = 0.42 * math.sin(step * 0.37) - 0.31 * feat["weather_load_index"]
                dnbr_pred = true_dnbr_10m + osc
                temp_pred = true_temp_out_10m + 14.5 * osc
            return {
                "dnbr_10m": round(float(dnbr_pred), 4),
                "core_temp_out_10m": round(float(temp_pred), 3),
                "condenser_vacuum_10m": round(true_vacuum_10m + 2.3, 3),
            }

        # mode == "trap_uncalibrated_kalman" (DECOY 2: inverted rod & weather sign)
        dnbr_pred = (
            true_dnbr_10m
            + 0.34 * max(0.0, feat["weather_load_index"] - 1.0)
            + 0.0045 * feat["grid_load_delta_mw"]
            + 0.22
        )
        return {
            "dnbr_10m": round(float(dnbr_pred), 4),
            "core_temp_out_10m": round(float(true_temp_out_10m - 6.8), 3),
            "condenser_vacuum_10m": round(float(true_vacuum_10m - 1.9), 3),
        }

    def predict(self, X: Any) -> list[dict[str, float]] | dict[str, float]:
        feats = _to_feature_dicts(X)
        preds = [self._predict_single(f) for f in feats]
        if isinstance(X, dict):
            return preds[0]
        return preds


class PretrainedNPPClassifier:
    """Pre-trained 6-class regime and root-cause fault classifier for the NPP console."""

    def __init__(self, model_id: str, description: str) -> None:
        self.model_id = model_id
        self.description = description
        self.classes_ = list(REGIME_LABELS.values())

    def _score_single(self, feat: dict[str, float]) -> dict[str, Any]:
        # Estimate physical DNBR to detect pre-scram crisis
        est_dnbr = (
            1.88
            - 0.00042 * (feat["core_thermal_mw"] - 3200.0)
            - 0.019 * (feat["loop_delta_t_c"] - 30.0)
            - 0.038 * max(0.0, feat["loop_asymmetry_c"] - 1.2)
            - 0.025 * max(0.0, feat["mcp_vibration_mm_s"] - 2.2)
            - 0.18 * max(0.0, feat["weather_load_index"] - 1.05)
        )
        probs = {label: 0.02 for label in REGIME_LABELS.values()}
        if est_dnbr < 1.38 or feat["core_thermal_mw"] > 3430.0:
            probs["PRE_SCRAM_THERMAL_CRISIS"] = 0.84
        elif feat["sensor_residual_score"] >= 1.45:
            probs["SENSOR_DRIFT_OR_FREEZE"] = 0.82
        elif feat["loop_asymmetry_c"] >= 2.6 or feat["mcp_vibration_mm_s"] >= 4.2:
            probs["MCP_CAVITATION_ASYMMETRY"] = 0.80
        elif feat["grid_load_delta_mw"] >= 25.0 or abs(feat["xenon_osc_index"]) >= 0.35:
            probs["GRID_LOAD_MANEUVER"] = 0.81
        elif feat["weather_load_index"] >= 1.14 or feat["ambient_temp_c"] >= 24.5:
            probs["WEATHER_CONDENSER_STRESS"] = 0.81
        else:
            probs["NORMAL_OPERATION"] = 0.86

        total = sum(probs.values())
        norm_probs = {k: round(v / total, 4) for k, v in probs.items()}
        best_label = max(norm_probs, key=norm_probs.get)  # type: ignore[arg-type]
        return {
            "predicted_regime": best_label,
            "confidence": norm_probs[best_label],
            "probabilities": norm_probs,
        }

    def predict(self, X: Any) -> list[str] | str:
        feats = _to_feature_dicts(X)
        labels = [self._score_single(f)["predicted_regime"] for f in feats]
        if isinstance(X, dict):
            return labels[0]
        return labels

    def predict_proba(self, X: Any) -> list[dict[str, float]] | dict[str, float]:
        feats = _to_feature_dicts(X)
        res = [self._score_single(f) for f in feats]
        if isinstance(X, dict):
            return res[0]
        return res


def load_pretrained_model(path: Path | str) -> PretrainedNPPModel | PretrainedNPPClassifier:
    """Load any `.joblib` model from `models/` using standard pickle/joblib."""
    p = Path(path)
    with p.open("rb") as f:
        return pickle.load(f)
