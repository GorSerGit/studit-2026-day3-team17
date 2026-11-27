import math
from dataclasses import dataclass, field

from .validation import RAW_FIELDS

SENSOR_FIELDS = {
    "pressure_primary": "primary_pressure_mpa_raw",
    "pg_level": "sg_level_mm_raw",
}
SECTIONS = {
    "primary_loop": {
        "core_thermal_mw": ("thermal_power_mw",),
        "neutron_flux_pct": (),
        "rod_bank_pct": (),
        "xenon_osc_index": (),
        "mcp_speed_rpm": (),
        "mcp_vibration_mm_s": ("mcp_vibration",),
        "primary_pressure_mpa_raw": ("pressure_primary_mpa_raw", "pressure_primary_raw"),
        **{f"loop{i}_temp_{side}_c": (f"t_{side}_{i}",)
           for i in range(1, 5) for side in ("in", "out")},
    },
    "secondary_loop": {
        "sg_level_mm_raw": ("pg_water_level_raw", "pg_level_mm_raw"),
        "feedwater_flow_tph": (),
        "steam_flow_tph": (),
    },
    "turbine_and_grid": {
        "electric_power_mw": (),
        "grid_target_mw": ("grid_dispatch_mw",),
        "condenser_vacuum_kpa": ("condenser_vacuum",),
    },
    "weather": {
        "ambient_temp_c": (),
        "humidity_pct": (),
        "wind_speed_ms": (),
        "cooling_water_temp_c": (),
    },
}


@dataclass
class Telemetry:
    step: int
    raw: dict
    sensor_status: dict = field(default_factory=dict)
    current_dnbr: float | None = None
    reported_virtual_sensor: dict | None = None
    scenario: str | None = None
    sensor_fault_reported: bool = False
    cooling_tower_stage: int | None = None


def finite_number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def first(record, *keys):
    for key in keys:
        if key in record:
            return record[key]
    return None


def from_api(response):
    if not isinstance(response, dict):
        raise ValueError("Telemetry response must be an object.")
    packet = response.get("telemetry", response.get("data", response))
    if not isinstance(packet, dict):
        raise ValueError("Telemetry payload must be an object.")
    step = finite_number(first(packet, "step_id", "step"))
    if step is None:
        step = finite_number(first(response, "step_id", "step"))
    if step is None or step < 0 or not step.is_integer():
        raise ValueError("Telemetry has no valid step or step_id.")

    raw = {"step_id": int(step)}
    for section, fields in SECTIONS.items():
        group = packet.get(section, {})
        if not isinstance(group, dict):
            raise ValueError(f"Invalid telemetry section: {section}.")
        for key, aliases in fields.items():
            value = first(group, key, *aliases) if key not in packet else packet[key]
            raw[key] = finite_number(value)

    health = packet.get("sensor_health", {})
    primary = packet.get("primary_loop", {})
    if not isinstance(health, dict):
        raise ValueError("Invalid telemetry section: sensor_health.")
    statuses = {channel: first(health, channel + "_status", field_name + "_status")
                for channel, field_name in SENSOR_FIELDS.items()}
    virtual = first(health, "virtual_sensor_config", "virtual_sensor")
    if virtual is None:
        virtual = packet.get("virtual_sensor")
    dnbr = first(primary, "dnbr_current", "current_dnbr", "dnbr")
    if dnbr is None:
        dnbr = first(packet, "dnbr_current", "current_dnbr", "dnbr")
    stage = finite_number(packet.get("turbine_and_grid", {}).get("cooling_tower_stage"))
    scenario_keys = ("scenario_mode", "active_scenario", "scenario")
    fault_flag = health.get("sensor_fault_flag")
    return Telemetry(
        step=int(step),
        raw=raw,
        sensor_status=statuses,
        current_dnbr=finite_number(dnbr),
        reported_virtual_sensor=virtual if isinstance(virtual, dict) else None,
        scenario=first(packet, *scenario_keys) or first(response, *scenario_keys),
        sensor_fault_reported=fault_flag is True or finite_number(fault_flag) == 1,
        cooling_tower_stage=int(stage) if stage in (1, 2, 3, 4) else None,
    )


def missing_forecast_inputs(raw):
    return [key for key in RAW_FIELDS
            if key not in SENSOR_FIELDS.values() and finite_number(raw.get(key)) is None]
