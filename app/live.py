import time
import urllib.error
from collections import Counter
from pathlib import Path

from .explanations import ExplanationBuilder
from .replay import write_event
from .simulator import create_simulator_client, windows_default_interfaces
from .telemetry import from_api, missing_forecast_inputs

SCENARIOS = (
    "auto_weather_and_grid_cycle", "steady_nominal", "grid_dispatch_maneuver",
    "summer_heatwave_condenser", "sensor_drift_and_freeze", "mcp_cavitation",
    "pre_scram_crisis", "combined_stress_test",
)
IO_ERRORS = (OSError, ValueError)


class RejectedResponse(ValueError):
    pass


def check_response(response):
    if not isinstance(response, dict):
        raise ValueError("The simulator returned a non-object response.")
    state = str(response.get("status", "")).lower()
    if (response.get("ok") is False or response.get("success") is False
            or response.get("accepted") is False or response.get("error")
            or state in ("error", "failed", "rejected")):
        raise RejectedResponse("The simulator declined the request.")
    return response


def read_simulator(api):
    status = check_response(api.get_status())
    frame = from_api(check_response(api.get_telemetry()))
    return status, frame


def connect_simulator(client_type, key, interface_index=None):
    client = create_simulator_client(client_type, key, interface_index)
    try:
        status, frame = read_simulator(client)
    except urllib.error.HTTPError:
        raise
    except OSError:
        if interface_index is not None:
            raise
        for candidate in windows_default_interfaces():
            trial = create_simulator_client(client_type, key, candidate, timeout=4, status_attempts=1)
            try:
                status, frame = read_simulator(trial)
            except urllib.error.HTTPError:
                raise
            except OSError:
                continue
            client = create_simulator_client(client_type, key, candidate)
            return client, status, frame, candidate
        raise
    return client, status, frame, interface_index


def probe_api(api):
    status, frame = read_simulator(api)
    return {
        "status_fields": sorted(status),
        "step": frame.step,
        "scenario": frame.scenario,
        "missing_model_fields": missing_forecast_inputs(frame.raw),
        "sensor_status_present": sorted(key for key, value in frame.sensor_status.items() if value is not None),
        "current_dnbr_present": frame.current_dnbr is not None,
        "virtual_sensor_state_present": frame.reported_virtual_sensor is not None,
    }


def error_details(error, operation):
    code = getattr(error, "code", None)
    if isinstance(error, urllib.error.HTTPError):
        kind = "http_error"
    elif isinstance(error, urllib.error.URLError):
        kind = type(error.reason).__name__
    else:
        kind = type(error).__name__
    details = {"operation": operation, "error": kind, "http_code": code}
    if isinstance(error, ValueError):
        details["detail"] = str(error)
    return details


class VirtualSensorPublisher:
    """Track the single virtual sensor slot documented by the simulator."""

    def __init__(self):
        self.last_command = None
        self.pending = None

    @staticmethod
    def matches(command, status):
        if status.get("enabled") is not command["enabled"]:
            return False
        return not command["enabled"] or status.get("channel") == command["channel"]

    def choose(self, frame, snapshot):
        status = frame.reported_virtual_sensor or {}
        if self.pending is not None:
            if not isinstance(status.get("enabled"), bool):
                return None
            if self.matches(self.pending, status):
                self.last_command = self.pending
            else:
                self.last_command = None
            self.pending = None
        previous = self.last_command or {}
        previous_channel = previous.get("channel") if previous.get("enabled") else None
        if status.get("enabled") is True and status.get("channel") != previous_channel:
            return None
        if status.get("enabled") is False and previous_channel is not None:
            self.last_command = None
            previous_channel = None

        values = {name: details["restored"] for name, details in snapshot.sensors.items()
                  if details["restored"] is not None}
        channel = previous_channel if previous_channel in values else next(iter(values), None)
        if channel is not None:
            requested = {"enabled": True, "channel": channel, "ml_value": values[channel]}
        elif previous_channel is not None and not snapshot.sensors[previous_channel]["fault"]:
            requested = {"enabled": False, "channel": previous_channel}
        else:
            return None
        return None if requested == self.last_command else requested

    def send(self, api, command):
        try:
            check_response(api.send_control(virtual_sensor=command))
        except RejectedResponse:
            raise
        except urllib.error.HTTPError as exc:
            if exc.code >= 500:
                self.pending = command
            raise
        except IO_ERRORS:
            self.pending = command
            raise
        self.last_command = command


def record_ornith(journal, message):
    if message:
        write_event(journal, **message)


def publish_frame(api, journal, counts, virtual, frame, snapshot):
    command = virtual.choose(frame, snapshot)
    if command is not None:
        try:
            virtual.send(api, command)
            counts["virtual_sensor_acknowledged"] += 1
            write_event(journal, "virtual_sensor_acknowledged", step=frame.step, command=command)
        except IO_ERRORS as exc:
            counts["virtual_sensor_errors"] += 1
            write_event(journal, "live_error", step=frame.step, **error_details(exc, "virtual_sensor"))
            if getattr(exc, "code", None) in (401, 403):
                raise

    try:
        check_response(api.submit_forecast(**snapshot.submission))
        counts["forecasts_acknowledged"] += 1
        write_event(journal, "forecast_acknowledged", step=frame.step, model=snapshot.active_model_id)
    except IO_ERRORS as exc:
        counts["forecast_errors"] += 1
        write_event(journal, "live_error", step=frame.step, **error_details(exc, "submit_forecast"))
        if getattr(exc, "code", None) in (401, 403):
            raise


def run_live(pipeline, api, log_path, ticks, interval, scenario=None, dry_run=False,
             ornith_worker=None):
    if dry_run and scenario:
        raise ValueError("Dry run cannot change the scenario.")
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    counts = Counter()
    virtual = VirtualSensorPublisher()
    explanations = ExplanationBuilder(pipeline.routes)
    with path.open("w", encoding="utf-8") as journal:
        try:
            status = check_response(api.get_status())
            write_event(journal, "status_before", status=status)
            if scenario:
                check_response(api.set_scenario(scenario))
                write_event(journal, "scenario_set", scenario=scenario)
            for poll in range(ticks):
                started = time.monotonic()
                counts["polls"] += 1
                try:
                    response = check_response(api.get_telemetry())
                    frame = from_api(response)
                    snapshot = pipeline.process(frame)
                except IO_ERRORS as exc:
                    counts["telemetry_errors"] += 1
                    write_event(journal, "live_error", **error_details(exc, "get_telemetry"))
                    if getattr(exc, "code", None) in (401, 403):
                        raise
                else:
                    explanation = explanations.build(snapshot)
                    write_event(journal, "live_frame", **snapshot.to_dict(),
                                explanation=explanation.local_view() if explanation else None)
                    if snapshot.error:
                        counts["skipped_frames"] += 1
                        if ornith_worker and snapshot.error != "stale_or_duplicate_step":
                            ornith_worker.offer(None)
                    else:
                        counts["valid_frames"] += 1
                        if ornith_worker:
                            ornith_worker.offer(explanation)
                        if not dry_run:
                            publish_frame(api, journal, counts, virtual, frame, snapshot)
                if ornith_worker:
                    record_ornith(journal, ornith_worker.poll())
                if poll + 1 < ticks:
                    time.sleep(max(0.0, interval - (time.monotonic() - started)))
            try:
                write_event(journal, "status_after", status=check_response(api.get_status()))
            except IO_ERRORS as exc:
                write_event(journal, "live_error", **error_details(exc, "get_status_after"))
        finally:
            if ornith_worker:
                record_ornith(journal, ornith_worker.close())
            write_event(journal, "live_summary", counts=dict(counts), dry_run=dry_run)
    return dict(counts)
