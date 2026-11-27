import importlib
import json
import sys
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .telemetry import SENSOR_FIELDS, Telemetry, finite_number, missing_forecast_inputs
from .validation import CLASSIFIER, FORECAST, FULL, VIRTUAL, sha256

NORMAL = "NORMAL_OPERATION"
MANEUVER = "GRID_LOAD_MANEUVER"
WEATHER = "WEATHER_CONDENSER_STRESS"
SENSOR = "SENSOR_DRIFT_OR_FREEZE"
CAVITATION = "MCP_CAVITATION_ASYMMETRY"
CRISIS = "PRE_SCRAM_THERMAL_CRISIS"
PRIORITY = (CRISIS, CAVITATION, SENSOR, WEATHER, MANEUVER, NORMAL)

SENSOR_LIMIT = 1.45
CRITICAL_DNBR = 1.38
WARNING_DNBR = 1.55
NORMAL_VACUUM_LIMIT_KPA = 5.4
SECONDARY_LEVEL_LIMIT_MM = 45
MODE_THRESHOLDS = {
    CAVITATION: (("loop_asymmetry_c", 2.6), ("mcp_vibration_mm_s", 4.2)),
    WEATHER: (("weather_load_index", 1.14), ("ambient_temp_c", 24.5)),
    MANEUVER: (("grid_load_delta_mw", 25), ("xenon_osc_index", .35)),
}
CHANNELS = {
    "pressure_primary": ("expected_pressure_mpa", "primary_pressure_mpa_virtual", .35, .05),
    "pg_level": ("expected_sg_level_mm", "sg_level_mm_virtual", 25.0, 3.0),
}
FAULT_FLAGS = {
    "drift": "drift", "stuck": "freeze", "freeze": "freeze", "frozen": "freeze",
    "nan": "missing", "null": "missing", "missing": "missing", "fault": "server_fault",
    "failed": "server_fault", "invalid": "server_fault",
}


@dataclass
class Snapshot:
    step: int
    classifier_regime: str | None = None
    classifier_score: float | None = None
    regime: str | None = None
    route_reason: list = field(default_factory=list)
    flags: dict = field(default_factory=dict)
    sensors: dict = field(default_factory=dict)
    features: dict = field(default_factory=dict)
    assessment: dict = field(default_factory=dict)
    active_model_id: str | None = None
    forecast: dict | None = None
    forecast_sources: dict = field(default_factory=dict)
    submission: dict | None = None
    error: str | None = None

    def to_dict(self):
        return asdict(self)


class SoftSensor:
    def __init__(self, model):
        self.model = model
        self.history = {channel: deque(maxlen=10) for channel in CHANNELS}

    def clear(self):
        for values in self.history.values():
            values.clear()

    def observe(self, frame, features):
        observations = {}
        for channel, (expected_key, _, scale, expected_change) in CHANNELS.items():
            field_name = SENSOR_FIELDS[channel]
            raw = finite_number(frame.raw.get(field_name))
            expected = features[expected_key]
            values = self.history[channel]
            missing = raw is None or (channel == "pressure_primary" and raw <= 0)
            residual = None if missing else abs(raw - expected) / scale
            status = FAULT_FLAGS.get(str(frame.sensor_status.get(channel)).lower())
            if missing:
                values.clear()
                fault = status or "missing"
            else:
                values.append((raw, expected))
                frozen = (len(values) == values.maxlen
                          and max(v[0] for v in values) - min(v[0] for v in values) <= 1e-6
                          and max(v[1] for v in values) - min(v[1] for v in values) >= expected_change)
                fault = status or ("freeze" if frozen else None)
                if fault is None and residual >= SENSOR_LIMIT:
                    fault = "drift"
            observations[channel] = dict(raw=raw, expected=expected, normalized_residual=residual,
                                         fault=fault, restored=None)

        virtual = self.model.predict(frame.raw) if any(s["fault"] for s in observations.values()) else {}
        for channel, observation in observations.items():
            if observation["fault"]:
                value = finite_number(virtual.get(CHANNELS[channel][1]))
                if value is not None and (channel != "pressure_primary" or value > 0):
                    observation["restored"] = value
        return observations


def corrected_readings(raw, observations):
    corrected = dict(raw)
    for channel, observation in observations.items():
        if observation["restored"] is not None:
            corrected[SENSOR_FIELDS[channel]] = observation["restored"]
    return corrected


def valid_forecast(result):
    values = {target: finite_number(result.get(target)) for target in FORECAST}
    if any(value is None for value in values.values()):
        return None
    if (values["dnbr_10m"] <= 0 or values["condenser_vacuum_10m"] <= 0
            or values["core_temp_out_10m"] <= -273.15):
        return None
    return values


def triggered_thresholds(features, regime):
    matched = []
    for field, limit in MODE_THRESHOLDS[regime]:
        reading = features[field]
        value = abs(reading) if field == "xenon_osc_index" else reading
        if value >= limit:
            matched.append((field, value, limit))
    return matched


def inspect_conditions(frame, features, sensors):
    flags = {}
    if frame.current_dnbr is not None and 0 < frame.current_dnbr < CRITICAL_DNBR:
        flags[CRISIS] = "current_dnbr_below_limit"
    if triggered_thresholds(features, CAVITATION):
        flags[CAVITATION] = "loop_asymmetry_or_pump_vibration"
    if (frame.sensor_fault_reported or any(s["fault"] for s in sensors.values())
            or features["sensor_residual_score"] >= SENSOR_LIMIT):
        flags[SENSOR] = "sensor_status_or_balance"
    if triggered_thresholds(features, WEATHER):
        flags[WEATHER] = "weather_index_or_air_temperature"
    if triggered_thresholds(features, MANEUVER):
        flags[MANEUVER] = "dispatch_gap_or_xenon"
    return flags


def assess(snapshot, frame):
    forecast_dnbr = snapshot.forecast["dnbr_10m"] if snapshot.forecast else None
    dnbr = frame.current_dnbr if frame.current_dnbr is not None and frame.current_dnbr > 0 else None
    dnbr_for_alert = min(
        (value for value in (dnbr, forecast_dnbr) if value is not None),
        default=float("inf"),
    )
    if CRISIS in snapshot.flags or dnbr_for_alert < CRITICAL_DNBR:
        primary = "critical"
    elif CAVITATION in snapshot.flags or dnbr_for_alert < WARNING_DNBR:
        primary = "warning"
    else:
        primary = "normal" if dnbr is not None or forecast_dnbr is not None else "unknown"

    sg = snapshot.sensors["pg_level"]
    level = sg["restored"] if sg["fault"] else sg["raw"]
    if level is None:
        secondary = "unknown"
    else:
        secondary = "warning" if abs(level) > SECONDARY_LEVEL_LIMIT_MM else "normal"

    features = snapshot.features
    turbine_warning = WEATHER in snapshot.flags or features["condenser_vacuum_kpa"] > NORMAL_VACUUM_LIMIT_KPA
    return {
        "primary": primary,
        "secondary": secondary,
        "turbine": "warning" if turbine_warning else "normal",
        "sensors": "warning" if SENSOR in snapshot.flags else "normal",
        "current_dnbr": dnbr,
        "forecast_dnbr": forecast_dnbr,
        "feedwater_minus_steam_tph": features["feedwater_flow_tph"] - features["steam_flow_tph"],
    }


class ForecastPipeline:
    def __init__(self, models, routes, compute_features):
        self.models = models
        self.routes = routes
        self.compute_features = compute_features
        self.soft_sensor = SoftSensor(models[VIRTUAL])
        self.previous_step = None
        self.previous_scenario = None

    def process(self, frame: Telemetry):
        snapshot = Snapshot(frame.step)
        scenario_changed = (
            self.previous_scenario is not None
            and frame.scenario is not None
            and frame.scenario != self.previous_scenario
        )
        if self.previous_step is not None and frame.step <= self.previous_step and not scenario_changed:
            snapshot.error = "stale_or_duplicate_step"
            return snapshot
        if scenario_changed or frame.step != (self.previous_step or 0) + 1:
            self.soft_sensor.clear()
        self.previous_step = frame.step
        self.previous_scenario = frame.scenario or self.previous_scenario
        missing = missing_forecast_inputs(frame.raw)
        if missing:
            self.soft_sensor.clear()
            snapshot.error = "missing_inputs: " + ", ".join(missing)
            return snapshot

        snapshot.features = self.compute_features(frame.raw)
        snapshot.sensors = self.soft_sensor.observe(frame, snapshot.features)
        snapshot.flags = inspect_conditions(frame, snapshot.features, snapshot.sensors)
        classifier = self.models[CLASSIFIER].predict_proba(frame.raw)
        snapshot.classifier_regime = classifier["predicted_regime"]
        snapshot.classifier_score = classifier["confidence"]
        snapshot.regime = next(
            label for label in PRIORITY
            if label in snapshot.flags or label == snapshot.classifier_regime or label == NORMAL
        )
        snapshot.route_reason = [f"classifier:{snapshot.classifier_regime}"]
        snapshot.route_reason.extend(f"rule:{label}={reason}" for label, reason in snapshot.flags.items())
        route = self.routes[snapshot.regime]
        corrected = corrected_readings(frame.raw, snapshot.sensors)
        if any(observation["restored"] is not None for observation in snapshot.sensors.values()):
            snapshot.route_reason.append("virtual_sensor:inputs_restored")
            if "with_virtual_sensor" in route:
                route = route["with_virtual_sensor"]
                snapshot.route_reason.append("route:validated_after_sensor_restoration")

        for model_id in (route["primary"], *route["fallbacks"]):
            try:
                forecast = valid_forecast(self.models[model_id].predict(corrected))
            except (ArithmeticError, TypeError, ValueError, AttributeError) as exc:
                snapshot.route_reason.append(f"model_error:{model_id}:{type(exc).__name__}")
                continue
            if forecast is None:
                snapshot.route_reason.append(f"invalid_output:{model_id}")
                continue
            snapshot.active_model_id = model_id
            snapshot.forecast = forecast
            snapshot.forecast_sources = dict.fromkeys(FORECAST, model_id)
            snapshot.submission = dict(active_model_id=model_id, predicted_regime=snapshot.regime, **forecast)
            break

        if snapshot.forecast is None:
            snapshot.error = "no_valid_complete_forecast"

        snapshot.assessment = assess(snapshot, frame)
        return snapshot


def pack_module(pack, name):
    pack = Path(pack).resolve()
    if str(pack) not in sys.path:
        sys.path.insert(0, str(pack))
    module = importlib.import_module(name)
    if Path(module.__file__).resolve().parent != pack:
        raise ValueError(f"{name} was loaded from outside the participant pack.")
    return module


def load_pipeline(pack, registry_path):
    registry = json.loads(Path(registry_path).read_text(encoding="utf-8"))
    routes = registry["routes"]
    excluded = set(registry["excluded_from_routing"])
    if set(routes) != set(PRIORITY):
        raise ValueError("Registry must contain a route for every regime.")
    selected = set()
    if "with_virtual_sensor" not in routes[SENSOR]:
        raise ValueError("Run validate to add the model ranking after sensor restoration.")
    for route in (*routes.values(), routes[SENSOR]["with_virtual_sensor"]):
        route_ids = [route["primary"], *route["fallbacks"]]
        if len(set(route_ids)) != len(route_ids) or any(i not in FULL or i in excluded for i in route_ids):
            raise ValueError("Registry contains an invalid or excluded forecast model.")
        selected.update(route_ids)
    module = pack_module(pack, "npp_models")
    models = {}
    for model_id in sorted(selected | {CLASSIFIER, VIRTUAL}):
        file = Path(pack) / "models" / f"{model_id}.joblib"
        if sha256(file) != registry["fingerprints"]["model_sha256"][model_id]:
            raise ValueError(f"{model_id} has changed. Run validate to rebuild the registry.")
        models[model_id] = module.load_pretrained_model(file)
    return ForecastPipeline(models, routes, module.compute_engineered_features), registry
