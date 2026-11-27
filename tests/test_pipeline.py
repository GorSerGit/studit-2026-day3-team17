import contextlib
import io
import json
import unittest
import urllib.request
from threading import Event
from unittest.mock import patch

from app.__main__ import DEFAULT_PACK, ROOT
from app.explanations import ExplanationBuilder
from app.live import connect_simulator, probe_api, run_live
from app.ornith import MODEL_ID, RESPONSE_TIMEOUT, OrnithWorker, ask_ornith, validate_answer
from app.pipeline import CAVITATION, CRISIS, MANEUVER, NORMAL, SENSOR, WEATHER, load_pipeline, pack_module
from app.simulator import create_simulator_client
from app.telemetry import SECTIONS, Telemetry, from_api
from app.validation import FORECAST, read_samples


def http_frame(raw, step=None, virtual=None, **health):
    packet = {"step": raw["step_id"] if step is None else step, "sensor_health": health}
    if virtual is not None:
        health["virtual_sensor"] = virtual
    for section, keys in SECTIONS.items():
        packet[section] = {aliases[0] if aliases else key: raw.get(key) for key, aliases in keys.items()}
    return {"telemetry": packet}


class FakeAPI:
    def __init__(self, frames, forecast_failure=False, control_failure=False):
        self.frames = iter(frames)
        self.forecast_failure = forecast_failure
        self.control_failure = control_failure
        self.writes = []

    def get_status(self):
        return {"active_scenario": "fixture"}

    def get_telemetry(self):
        return next(self.frames)

    def set_scenario(self, scenario):
        self.writes.append(("scenario", scenario))
        return {"success": True}

    def send_control(self, **kwargs):
        self.writes.append(("control", kwargs))
        if self.control_failure:
            self.control_failure = False
            raise TimeoutError
        return {"success": True}

    def submit_forecast(self, **kwargs):
        self.writes.append(("forecast", kwargs))
        if self.forecast_failure:
            self.forecast_failure = False
            raise TimeoutError
        return {"accepted": True}


class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pipeline, _ = load_pipeline(DEFAULT_PACK, ROOT / "reports" / "model_registry.json")
        csv_path = DEFAULT_PACK / "data" / "historical_regimes_validation.csv"
        cls.samples = {s.raw["step_id"]: s for s in read_samples(csv_path, pipeline.routes)}

    def setUp(self):
        self.pipeline, _ = load_pipeline(DEFAULT_PACK, ROOT / "reports" / "model_registry.json")
        self.normal = self.samples[1].raw

    def run_with_journal(self, api, count, **kwargs):
        journal = io.StringIO()
        with patch("app.live.Path.open", return_value=contextlib.nullcontext(journal)), patch("app.live.Path.mkdir"):
            stats = run_live(self.pipeline, api, "fixture.jsonl", count, 0, **kwargs)
        return stats, [json.loads(line) for line in journal.getvalue().splitlines()]

    def test_air_grid_sensor_and_other_regimes_switch_routes(self):
        expected = (
            (1, NORMAL, "steady_core"), (301, MANEUVER, "load_maneuver"),
            (541, WEATHER, "weather_condenser"), (781, SENSOR, "steady_core"),
            (961, CAVITATION, "steady_core"), (1101, CRISIS, "weather_condenser"),
        )
        for step, regime, model in expected:
            with self.subTest(step=step):
                snapshot = self.pipeline.process(Telemetry(step, self.samples[step].raw))
                self.assertIsNone(snapshot.error)
                self.assertEqual(snapshot.regime, regime)
                self.assertEqual(snapshot.active_model_id, "model_" + model)
                self.assertEqual(snapshot.forecast, {k: snapshot.submission[k] for k in FORECAST})
                if regime == SENSOR:
                    self.assertIn("route:validated_after_sensor_restoration", snapshot.route_reason)
                    self.assertEqual({key for key, s in snapshot.sensors.items() if s["restored"] is not None},
                                     {"pressure_primary", "pg_level"})

    def test_adapter_keeps_missing_sensor_and_optional_dnbr(self):
        packet = http_frame({**self.normal, "sg_level_mm_raw": "NaN"}, pg_level_status="nan")
        frame = from_api(packet)
        self.assertEqual(frame.sensor_status["pg_level"], "nan")
        self.assertIsNone(frame.raw["sg_level_mm_raw"])
        snapshot = self.pipeline.process(frame)
        self.assertEqual(snapshot.regime, SENSOR)
        self.assertIsNone(snapshot.assessment["current_dnbr"])
        self.assertEqual(snapshot.sensors["pg_level"]["fault"], "missing")

    def test_live_simulator_metadata_uses_actual_field_names(self):
        payload = http_frame(self.normal, sensor_fault_flag=1)
        packet = payload["telemetry"]
        packet["scenario_mode"] = "sensor_drift_and_freeze"
        packet["sensor_health"]["virtual_sensor_config"] = {
            "enabled": True, "channel": "pressure_primary", "ml_value": 16.2
        }
        packet["turbine_and_grid"]["cooling_tower_stage"] = 2

        frame = from_api(payload)
        self.assertEqual(frame.scenario, "sensor_drift_and_freeze")
        self.assertEqual(frame.cooling_tower_stage, 2)
        self.assertTrue(frame.sensor_fault_reported)
        self.assertEqual(frame.reported_virtual_sensor["channel"], "pressure_primary")
        snapshot = self.pipeline.process(frame)
        self.assertEqual(snapshot.regime, SENSOR)
        self.assertFalse(any(item["restored"] is not None for item in snapshot.sensors.values()))

    def test_connection_falls_back_from_a_timed_out_default_route(self):
        client_type = pack_module(DEFAULT_PACK, "npp_api_client").NPPAutomationClient
        timeout = urllib.error.URLError(TimeoutError())
        with (patch("app.live.windows_default_interfaces", return_value=[16]),
              patch("app.simulator.sys.platform", "win32"),
              patch("urllib.request.urlopen", side_effect=timeout),
              patch("app.simulator.request_json_on_interface",
                    side_effect=[{"step_id": 1}, http_frame(self.normal), {"step_id": 2}]) as request):
            client, status, frame, route = connect_simulator(client_type, "fixture")
            self.assertEqual((status["step_id"], frame.step, route), (1, 1, 16))
            self.assertEqual(client.get_status()["step_id"], 2)
            self.assertEqual([call.args[-1] for call in request.call_args_list], [16, 16, 16])
            self.assertEqual([call.args[4] for call in request.call_args_list], [4, 4, 12])

    def test_connection_reports_auth_error_without_fallback(self):
        client_type = pack_module(DEFAULT_PACK, "npp_api_client").NPPAutomationClient
        rejected = urllib.error.HTTPError("http://fixture", 401, "Unauthorized", None, None)
        with (patch("urllib.request.urlopen", side_effect=rejected),
              patch("app.live.windows_default_interfaces") as discover):
            with self.assertRaises(urllib.error.HTTPError) as error:
                connect_simulator(client_type, "fixture")
            self.assertEqual(error.exception.code, 401)
            discover.assert_not_called()

    def test_direct_route_retries_status_and_preserves_single_forecast_request(self):
        client_type = pack_module(DEFAULT_PACK, "npp_api_client").NPPAutomationClient
        with patch("app.simulator.sys.platform", "win32"):
            client = create_simulator_client(client_type, "fixture", 6)
            with patch("app.simulator.time.sleep"), patch(
                "app.simulator.request_json_on_interface", side_effect=[TimeoutError(), {"step_id": 7}]
            ) as request:
                self.assertEqual(client.get_status()["step_id"], 7)
                self.assertEqual(request.call_count, 2)
                self.assertTrue(all(record.args[1] == "GET" for record in request.call_args_list))

            with patch("app.simulator.request_json_on_interface", side_effect=TimeoutError) as request:
                with self.assertRaises(TimeoutError):
                    client.submit_forecast("model_steady_core", NORMAL, 1.7, 321.0, 4.5)
                self.assertEqual(request.call_count, 1)
                self.assertEqual(request.call_args.args[1], "POST")

    def test_required_numeric_value_cannot_be_defaulted(self):
        packet = http_frame({**self.normal, "ambient_temp_c": None})
        snapshot = self.pipeline.process(from_api(packet))
        self.assertIn("ambient_temp_c", snapshot.error)
        self.assertIsNone(snapshot.submission)

    def test_freeze_detected_and_clears_when_channel_recovers(self):
        for step in range(1, 11):
            raw = dict(self.normal, step_id=step, core_thermal_mw=3200 + step * 10,
                       primary_pressure_mpa_raw=16.2)
            snapshot = self.pipeline.process(Telemetry(step, raw))
        self.assertEqual(snapshot.sensors["pressure_primary"]["fault"], "freeze")
        raw.update(step_id=11, primary_pressure_mpa_raw=snapshot.sensors["pressure_primary"]["expected"])
        snapshot = self.pipeline.process(Telemetry(11, raw))
        self.assertIsNone(snapshot.sensors["pressure_primary"]["fault"])

    def test_invalid_primary_model_uses_next_ranked_model(self):
        primary = self.pipeline.routes[NORMAL]["primary"]
        fallback = self.pipeline.routes[NORMAL]["fallbacks"][0]
        with patch.object(self.pipeline.models[primary], "predict", return_value={"dnbr_10m": float("nan")}):
            snapshot = self.pipeline.process(Telemetry(1, self.normal))
        self.assertEqual(snapshot.active_model_id, fallback)
        self.assertIn(f"invalid_output:{primary}", snapshot.route_reason)

    def test_control_recovers_and_duplicate_telemetry_does_not_send(self):
        faulty = http_frame({**self.normal, "sg_level_mm_raw": None})
        api = FakeAPI((faulty, faulty, http_frame(self.normal, step=2)))
        counts, events = self.run_with_journal(api, 3, scenario="sensor_drift_and_freeze")
        commands = [data["virtual_sensor"] for kind, data in api.writes if kind == "control"]
        self.assertEqual([command["enabled"] for command in commands], [True, False])
        self.assertTrue(all(command["channel"] == "pg_level" for command in commands))
        self.assertEqual(counts["forecasts_acknowledged"], 2)
        self.assertEqual(counts["skipped_frames"], 1)
        self.assertIn("virtual_sensor_acknowledged", {e["event"] for e in events})

    def test_forecast_timeout_skips_reposting_same_step(self):
        first = http_frame(self.normal)
        api = FakeAPI((first, first, http_frame(self.normal, step=2)), forecast_failure=True)
        counts, _ = self.run_with_journal(api, 3)
        self.assertEqual(counts["forecast_errors"], 1)
        self.assertEqual(counts["forecasts_acknowledged"], 1)
        self.assertEqual(sum(1 for action, _ in api.writes if action == "forecast"), 2)

    def test_uncertain_virtual_write_waits_for_reported_state(self):
        raw = {**self.normal, "sg_level_mm_raw": None}
        reports_active = {"enabled": True, "channel": "pg_level"}
        api = FakeAPI((http_frame(raw), http_frame(raw, step=2), http_frame(raw, step=3, virtual=reports_active)),
                      control_failure=True)
        counts, _ = self.run_with_journal(api, 3)
        self.assertEqual(counts["virtual_sensor_errors"], 1)
        self.assertEqual(counts["forecasts_acknowledged"], 3)
        self.assertEqual(sum(1 for action, _ in api.writes if action == "control"), 1)

    def test_dry_run_and_probe(self):
        frame = http_frame(self.normal)
        self.assertEqual(probe_api(FakeAPI((frame,)))["missing_model_fields"], [])
        api = FakeAPI((frame,))
        counts, _ = self.run_with_journal(api, 1, dry_run=True)
        self.assertEqual(counts["valid_frames"], 1)
        self.assertFalse(api.writes)

    def test_ornith_failure_does_not_prevent_forecast_submission(self):
        def fail(_key, _context):
            raise TimeoutError

        api = FakeAPI((http_frame(self.samples[301].raw),))
        counts, events = self.run_with_journal(api, 1, ornith_worker=OrnithWorker("fixture", explain=fail))
        self.assertEqual(counts["forecasts_acknowledged"], 1)
        self.assertTrue(any(event["event"] == "ornith_error" for event in events))
        frame = next(event for event in events if event["event"] == "live_frame")
        self.assertTrue(frame["explanation"]["text"])

    def test_nominal_frame_uses_local_evidence_without_ornith_call(self):
        with patch("app.ornith.ask_ornith") as mocked:
            api = FakeAPI((http_frame(self.normal),))
            _, events = self.run_with_journal(api, 1, ornith_worker=OrnithWorker("fixture", explain=mocked))
            mocked.assert_not_called()
        frame = next(event for event in events if event["event"] == "live_frame")
        self.assertFalse(frame["explanation"]["ornith_candidate"])
        self.assertEqual(frame["explanation"]["historical_evidence"]["model_id"], "model_steady_core")

    def test_local_explanation_after_restoration_uses_correct_validation_route(self):
        builder = ExplanationBuilder(self.pipeline.routes)
        builder.build(self.pipeline.process(Telemetry(1, self.normal)))
        frame = self.pipeline.process(Telemetry(781, self.samples[781].raw))
        explanation = builder.build(frame)
        context = explanation.context()
        evidence = explanation.local_view()["historical_evidence"]
        self.assertIn("Режим сменился", context["observed"])
        self.assertIn("уровня парогенератора", context["observed"])
        self.assertIn("после восстановления", context["model_reason"])
        self.assertTrue(evidence["after_sensor_restoration"])
        route = self.pipeline.routes[SENSOR]["with_virtual_sensor"]
        self.assertEqual(evidence["audit_score"], route["audit_scores"][frame.active_model_id])
        self.assertEqual(evidence["audit_rows"], 72)
        self.assertNotIn("historical_evidence", context)

    def test_structured_answer_rejects_changed_ids_numbers_and_bad_json(self):
        context = {"step": 301, "reason_id": "dispatch_gap_or_xenon"}
        good = {**context, "text": "Начался манёвр мощности."}
        self.assertEqual(validate_answer(json.dumps(good), context), good["text"])
        bad = (
            json.dumps({**good, "step": 302}),
            json.dumps({**good, "reason_id": "normal"}),
            json.dumps({**good, "alternate": True}),
            json.dumps({**good, "text": "Мощность выросла на 25 мегаватт."}),
            '{"step":301,"step":301,"reason_id":"dispatch_gap_or_xenon","text":"Манёвр."}',
            "обычный текст",
        )
        for raw in bad:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                validate_answer(raw, context)

    def test_ornith_deduplicates_event_and_discards_old_response(self):
        builder = ExplanationBuilder(self.pipeline.routes)
        started, release = Event(), Event()
        calls = []

        def explain(_key, context):
            calls.append(context)
            if context["step"] == 301:
                started.set()
                if not release.wait(3):
                    raise TimeoutError
            return json.dumps({"step": context["step"], "reason_id": context["reason_id"],
                               "text": "Проверенное пояснение."})

        worker = OrnithWorker("fixture", explain=explain)
        try:
            first = builder.build(self.pipeline.process(Telemetry(301, self.samples[301].raw)))
            worker.offer(first)
            self.assertTrue(started.wait(3))
            duplicate_event = builder.build(self.pipeline.process(Telemetry(302, self.samples[302].raw)))
            self.assertEqual(first.event_id, duplicate_event.event_id)
            worker.offer(duplicate_event)
            newer = builder.build(self.pipeline.process(Telemetry(541, self.samples[541].raw)))
            worker.offer(newer)
            release.set()
            worker.pending[1].result(timeout=3)
            self.assertEqual(worker.poll()["event"], "ornith_discarded")
            worker.pending[1].result(timeout=3)
            answered = worker.poll()
            self.assertEqual(answered["event"], "ornith_explanation")
            self.assertEqual(answered["event_id"], newer.event_id)
            self.assertEqual([context["step"] for context in calls], [301, 541])
        finally:
            release.set()
            worker.close()

    def test_official_client_and_ornith_request_formats(self):
        client = pack_module(DEFAULT_PACK, "npp_api_client").NPPAutomationClient("fixture")
        forecast = {"active_model_id": "model_steady_core", "predicted_regime": NORMAL,
                    "dnbr_10m": 1.7, "core_temp_out_10m": 321, "condenser_vacuum_10m": 4.5}
        with patch.object(urllib.request, "urlopen", return_value=io.BytesIO(b'{"accepted":true}')) as transport:
            self.assertTrue(client.submit_forecast(**forecast)["accepted"])
            request = transport.call_args.args[0]
            self.assertTrue(request.full_url.endswith("/api/v1/npp/telemetry/submit_forecast"))
            self.assertEqual(json.loads(request.data), forecast)
        response = io.BytesIO(b'{"choices":[{"message":{"content":"OK"}}]}')
        with patch.object(urllib.request, "urlopen", return_value=response) as transport:
            self.assertEqual(ask_ornith("fixture", forecast), "OK")
            request = transport.call_args.args[0]
            self.assertTrue(request.full_url.endswith("/v1/chat/completions"))
            payload = json.loads(request.data)
            self.assertEqual(payload["model"], MODEL_ID)
            self.assertEqual(payload["max_tokens"], 160)
            self.assertEqual(transport.call_args.kwargs["timeout"], RESPONSE_TIMEOUT)
            self.assertEqual(json.loads(payload["messages"][1]["content"]), forecast)


if __name__ == "__main__":
    unittest.main()
