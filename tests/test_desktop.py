import io
import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PyQt5.QtCore import QPoint, Qt
from PyQt5.QtTest import QTest

from app.__main__ import DEFAULT_PACK, ROOT
from app.desktop.theme import DARK, LIGHT
from app.desktop.window import ConsoleWindow, create_application
from app.explanations import REGIME_LABELS
from app.pipeline import NORMAL, SENSOR
from app.validation import read_samples


class SimulatorFixture:
    def __init__(self, raw):
        self.raw = raw
        self.step = 0
        self.scenario = "steady_nominal"
        self.requests = []
        self.reject_control = False

    def get_status(self):
        accepted = sum(kind == "forecast" for kind, _ in self.requests)
        return {"active_scenario": self.scenario, "forecast_submissions": accepted,
                "mean_dnbr_mae": .004 if accepted else None, "regime_accuracy": 1 if accepted else None}

    def get_telemetry(self):
        self.step += 1
        return {"telemetry": dict(self.raw, step_id=self.step, scenario=self.scenario)}

    def submit_forecast(self, **payload):
        self.requests.append(("forecast", payload))
        return {"accepted": True}

    def set_scenario(self, scenario):
        self.requests.append(("scenario", scenario))
        self.scenario = scenario
        self.step = 0
        return {"success": True}

    def send_control(self, **payload):
        self.requests.append(("control", payload))
        return {"accepted": not self.reject_control}


class DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        if os.name == "nt":
            fonts = Path(os.environ.get("SystemRoot", "C:/Windows")) / "Fonts"
            if fonts.is_dir():
                os.environ.setdefault("QT_QPA_FONTDIR", str(fonts))
        cls.app = create_application([])
        cls.app.setQuitOnLastWindowClosed(False)
        csv_path = DEFAULT_PACK / "data" / "historical_regimes_validation.csv"
        cls.samples = read_samples(csv_path, REGIME_LABELS)

    def setUp(self):
        self.window = ConsoleWindow(DEFAULT_PACK, ROOT / "reports")
        self.window.show()
        self.wait_until(lambda: self.window.view is not None)

    def tearDown(self):
        self.window.close()
        self.wait_until(lambda: not self.window.worker.isRunning())
        self.app.processEvents()

    def wait_until(self, condition, iterations=240):
        for _ in range(iterations):
            if condition():
                return
            QTest.qWait(15)
        self.fail("The interface did not reach the expected state.")

    def choose(self, combo, key):
        index = combo.findData(key)
        self.assertGreaterEqual(index, 0)
        combo.setCurrentIndex(index)
        combo.activated[int].emit(index)

    def click(self, widget):
        QTest.mouseClick(widget, Qt.LeftButton)

    def test_playback_virtual_sensors_forecasts_and_theme(self):
        view = self.window
        self.assertEqual(view.view.snapshot.step, 1)
        self.assertFalse(view.actions_panel.controls.hold.isEnabled())
        self.assertIs(view.theme, DARK)
        self.assertTrue(view.status_panel.mode.text())
        self.choose(view.cases, SENSOR)
        self.wait_until(lambda: view.view is not None and view.view.snapshot.step == 781)
        self.assertEqual(view.focus_panel.table.columnCount(), 3)
        self.assertEqual(view.focus_panel.table.rowCount(), 2)
        self.assertIn("МПа", view.focus_panel.table.item(0, 2).text())
        self.assertEqual(view.connection.text(), "Исторические данные")
        self.assertNotEqual(view.forecast_panel.metrics["dnbr_10m"].value.text(), "—")
        metric = view.forecast_panel.metrics["core_temp_out_10m"]
        self.click(metric)
        self.assertEqual(view.forecast_panel.target, "core_temp_out_10m")
        self.assertGreaterEqual(metric.value.height(), metric.value.fontMetrics().height())
        self.choose(view.rate, 24)
        self.click(view.play)
        self.wait_until(lambda: view.view.snapshot.step > 785)
        self.click(view.play)
        self.wait_until(lambda: not view.playing)
        self.assertGreater(len(view.plot_history), 3)
        self.click(view.theme_button)
        self.assertIs(view.theme, LIGHT)
        self.click(view.theme_button)
        self.assertIs(view.theme, DARK)

    def test_timeline_opens_full_history_and_sensor_event_before_playback(self):
        window = self.window
        panel = window.forecast_panel
        self.assertEqual(panel.slider.maximum(), 1199)
        slider = panel.slider
        QTest.mouseClick(slider, Qt.LeftButton, pos=QPoint(slider.width() - 1, slider.height() // 2))
        self.assertEqual(window.view.snapshot.step, 1200)
        self.click(panel.older)
        self.assertEqual(window.view.snapshot.step, 1150)
        self.click(panel.newer)
        self.assertEqual(window.view.snapshot.step, 1200)

        self.assertIn("Отказ датчика", window.timeline_events[780])
        self.choose(panel.events, 780)
        self.assertEqual(window.view.snapshot.step, 781)
        self.assertEqual(window.view.snapshot.regime, SENSOR)
        self.assertEqual(window.focus_panel.table.columnCount(), 3)
        self.assertIn("МПа", window.focus_panel.table.item(0, 2).text())
        self.assertIn("стационарная модель", panel.explanation.text())
        self.click(panel.details_button)
        self.assertEqual(window.detail_dialog.explanation.step, 781)
        self.assertIsNone(window.detail_dialog.commentary)
        window.detail_dialog.close()

        plot = panel.plot
        bounds = plot.plot_rect()
        QTest.mouseClick(plot, Qt.LeftButton, pos=QPoint(round(bounds.left()), round(bounds.bottom() + 7)))
        self.assertEqual(window.view.snapshot.step, 731)
        self.click(window.play)
        self.wait_until(lambda: window.view.snapshot.step > 731)
        self.assertLess(window.view.snapshot.step, 750)

    def test_live_timeline_keeps_prior_scenario_and_ornith_answer(self):
        window = self.window
        fixture = SimulatorFixture(self.samples[0].raw)
        with patch("app.desktop.worker.pack_module",
                   return_value=SimpleNamespace(NPPAutomationClient=lambda key: fixture)):
            window.worker.post("connect", "fixture", False)
            self.wait_until(lambda: window.source_mode == "live" and window.view is not None)
            window.worker.post("playing", False)
            self.wait_until(lambda: not window.playing)
            previous = window.view
            window.on_ornith(window.generation, {
                "event_id": previous.explanation.event_id, "step": previous.frame.step, "text": "Штатный режим."
            })
            fixture.raw = self.samples[540].raw
            self.choose(window.cases, "summer_heatwave_condenser")
            self.wait_until(lambda: len(window.plot_history) == 2 and window.view != previous)
            self.assertIn("Погодная нагрузка", window.timeline_events[1])
            self.assertEqual(window.view.frame.step, previous.frame.step)
            self.click(window.forecast_panel.older)
            self.assertIs(window.view, previous)
            self.assertEqual(window.forecast_panel.explanation.text(), "Штатный режим.")
            self.assertFalse(window.actions_panel.controls.hold.isEnabled())
            self.click(window.forecast_panel.follow)
            self.assertIs(window.view, window.plot_history[1])
            self.assertTrue(window.actions_panel.controls.hold.isEnabled())

    def test_quality_refresh_and_ornith_source(self):
        view = self.window
        quality = view.forecast_panel.quality
        self.assertEqual(quality.source_label.text(), "Контрольная выборка")
        self.assertIn("480", quality.count.text())
        self.assertIn("0,00468", quality.mae.text())
        self.assertEqual(view.forecast_panel.explanation_source.text(), "Локальное пояснение")

        fixture = SimulatorFixture(self.samples[0].raw)
        with patch("app.desktop.worker.pack_module",
                   return_value=SimpleNamespace(NPPAutomationClient=lambda key: fixture)):
            view.worker.post("connect", "test", False)
            self.wait_until(lambda: view.source_mode == "live" and "Прогнозов принято  1" == quality.count.text())
            self.assertIn("0,00400", quality.mae.text())
            self.assertIn("100,0", quality.accuracy.text())
            self.assertIsNotNone(quality.updated_at)
            view.worker.post("playing", False)
            self.wait_until(lambda: not view.playing)
            view.on_ornith(view.generation, {"event_id": view.explanation_event,
                                           "step": view.view.snapshot.step, "text": "Ответ для теста."})
            self.assertEqual(view.forecast_panel.explanation_source.text(), "Пояснение Ornith")
            self.assertEqual(view.actions_panel.log.entries[-1]["text"], "Получено пояснение Ornith.")
            view.on_quality(view.generation, None)
            self.assertIn("недоступно", quality.source_label.text())
            self.assertIn("0,00400", quality.mae.text())

    def test_warning_can_keep_nominal_regime_and_open_details(self):
        window = self.window
        fixture = SimulatorFixture(dict(self.samples[0].raw, condenser_vacuum_kpa=5.7))
        with patch("app.desktop.worker.pack_module",
                   return_value=SimpleNamespace(NPPAutomationClient=lambda key: fixture)):
            window.worker.post("connect", "fixture", False)
            self.wait_until(lambda: window.source_mode == "live" and window.view is not None)
            snapshot = window.view.snapshot
            self.assertEqual(snapshot.regime, NORMAL)
            self.assertEqual(snapshot.assessment["turbine"], "warning")
            self.assertTrue(all(sensor["fault"] is None for sensor in snapshot.sensors.values()))
            self.assertTrue(window.forecast_panel.details_button.isVisible())
            self.click(window.forecast_panel.details_button)
            details = window.detail_dialog.explanation.details
            self.assertTrue(any("5,70 кПа" in line and "5,40 кПа" in line for line in details["signals"]))
            self.assertIsNone(window.detail_dialog.commentary)

    def test_sensor_details_use_actual_evidence_and_request_expanded_ornith_on_click(self):
        window = self.window
        self.assertFalse(window.forecast_panel.details_button.isVisible())
        self.choose(window.cases, SENSOR)
        self.wait_until(lambda: window.view is not None and window.view.snapshot.step == 781)
        self.click(window.forecast_panel.details_button)
        self.assertTrue(any("виртуальная оценка" in line
                            for line in window.detail_dialog.explanation.details["signals"]))
        self.assertIsNone(window.detail_dialog.commentary)

        posts = []
        fixture = SimulatorFixture(self.samples[780].raw)
        fixture.scenario = "sensor_drift_and_freeze"
        long_text = (
            "Показания двух каналов расходятся с расчётным балансом. Поэтому приложение сначала восстанавливает "
            "недостоверные значения и проверяет, что они пригодны для прогноза. Для исправленных данных выбрана "
            "стационарная модель, которая лучше показала себя на историческом отрезке после восстановления. "
            "Дальнейшая оценка опирается на восстановленные входы, а исходные показания остаются доступны для сравнения."
        )

        def gateway(req, timeout):
            payload = json.loads(req.data)
            context = json.loads(payload["messages"][1]["content"])
            posts.append((payload["max_tokens"], context))
            answer = json.dumps({"step": context["step"], "reason_id": context["reason_id"],
                                 "text": long_text if "details" in context else "Проверены показания датчиков."})
            return io.BytesIO(json.dumps({"choices": [{"message": {"content": answer}}]}).encode())

        with (patch("app.desktop.worker.pack_module",
                    return_value=SimpleNamespace(NPPAutomationClient=lambda key: fixture)),
              patch("app.desktop.worker.LIVE_POLL_INTERVAL", 0.05),
              patch("app.ornith.urllib.request.urlopen", side_effect=gateway)):
            window.worker.post("connect", "fixture", True)
            self.wait_until(lambda: window.source_mode == "live" and len(window.plot_history) >= 2)
            window.worker.post("playing", False)
            self.wait_until(lambda: not window.playing)
            self.assertFalse(any("details" in context for _, context in posts))

            first, second = window.plot_history[:2]
            self.assertEqual(first.explanation.event_id, second.explanation.event_id)
            for index in (0, 1):
                window.forecast_panel.slider.setValue(index)
                self.click(window.forecast_panel.details_button)
                self.wait_until(lambda: window.detail_dialog.commentary.text() == long_text)
                window.detail_dialog.close()

            detailed = [context for limit, context in posts if limit == 320]
            self.assertEqual([context["step"] for context in detailed], [first.frame.step, second.frame.step])
            self.assertTrue(all(context["details"]["signals"] for context in detailed))
            self.assertTrue(any(entry["text"] == "Получено развёрнутое пояснение Ornith."
                                for entry in window.actions_panel.log.entries))


    def test_live_controls_and_scenario_use_explicit_api_calls(self):
        view = self.window
        fixture = SimulatorFixture(self.samples[0].raw)
        with patch("app.desktop.worker.pack_module",
                   return_value=SimpleNamespace(NPPAutomationClient=lambda key: fixture)):
            view.worker.post("connect", "test", False)
            self.wait_until(lambda: view.source_mode == "live" and view.actions_panel.controls.hold.isEnabled())
            self.wait_until(lambda: any(kind == "forecast" for kind, _ in fixture.requests))
            view.worker.post("playing", False)
            self.wait_until(lambda: not view.playing)
            controls = view.actions_panel.controls
            controls.feed.setValue(30)
            fixture.reject_control = True
            self.click(controls.apply_button)
            self.wait_until(lambda: not controls.in_flight)
            self.assertIn("feedwater_flow_trim", controls.dirty)
            fixture.reject_control = False
            self.click(controls.apply_button)
            self.wait_until(lambda: not controls.in_flight and not controls.dirty)
            self.assertIn(("control", {"feedwater_flow_trim": 30}), fixture.requests)
            self.click(controls.virtual)
            self.assertFalse(controls.virtual.isChecked())
            self.choose(view.cases, "summer_heatwave_condenser")
            self.wait_until(lambda: view.scenario == "summer_heatwave_condenser" and view.view is not None)
            self.assertFalse(controls.virtual.isChecked())
            self.assertIn(("scenario", "summer_heatwave_condenser"), fixture.requests)
            self.choose(view.source, "history")
            self.wait_until(lambda: view.source_mode == "history")
            self.assertFalse(controls.hold.isEnabled())


if __name__ == "__main__":
    unittest.main()
