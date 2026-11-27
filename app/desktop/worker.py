import json
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from queue import Empty, Queue

from PyQt5.QtCore import QThread, pyqtSignal

from ..explanations import Explanation, ExplanationBuilder, REGIME_LABELS
from ..live import IO_ERRORS, VirtualSensorPublisher, check_response, connect_simulator, error_details
from ..ornith import OrnithWorker
from ..pipeline import ForecastPipeline, Snapshot, load_pipeline, pack_module
from ..telemetry import Telemetry, finite_number, from_api, missing_forecast_inputs
from ..validation import read_samples

ALL_HISTORY = "all"
HISTORY_CASES = ((ALL_HISTORY, "Все исторические режимы"), *(
    (code, label[:1].upper() + label[1:]) for code, label in REGIME_LABELS.items()
))
LIVE_CASES = (
    ("auto_weather_and_grid_cycle", "Автоматический цикл"),
    ("steady_nominal", "Штатная работа"),
    ("grid_dispatch_maneuver", "Манёвр мощности"),
    ("summer_heatwave_condenser", "Погодная нагрузка"),
    ("sensor_drift_and_freeze", "Отказ датчиков"),
    ("mcp_cavitation", "Кавитация ГЦН"),
    ("pre_scram_crisis", "Предаварийный режим"),
    ("combined_stress_test", "Смешанный сценарий"),
)
ACTIONS = {"HOLD": "Сохранение режима", "PREVENTIVE_DERATE": "Разгрузка", "AZ5_SCRAM": "АЗ-5"}
CONTROL_LABELS = {"rod_bank_pct": "Стержни", "feedwater_flow_trim": "Питательная вода",
                  "cooling_tower_stage": "Ступень градирен"}
MOSCOW = timezone(timedelta(hours=3))
LIVE_POLL_INTERVAL = 2.0
QUALITY_REFRESH_INTERVAL = 10.0


@dataclass(frozen=True)
class FrameView:
    generation: int
    frame: Telemetry
    snapshot: Snapshot
    explanation: Explanation | None
    position: int
    total: int


def error_text(exc):
    details = error_details(exc, "simulator")
    if details["http_code"] in (401, 403):
        return f"Симулятор отклонил ключ (HTTP {details['http_code']})."
    if details["http_code"]:
        return f"Симулятор вернул HTTP {details['http_code']}."
    if details["error"] in ("TimeoutError", "RemoteDisconnected", "ConnectionResetError"):
        return "От симулятора не получен HTTP-ответ."
    if "detail" in details:
        return details["detail"]
    return "Не удалось связаться с симулятором."


def replay_quality(reports_path):
    try:
        summary = json.loads((reports_path / "replay_summary.json").read_text(encoding="utf-8"))
        total = finite_number(summary.get("audit_rows"))
        correct = finite_number(summary.get("audit_regime_correct"))
        mae = summary["audit_accuracy"]["adaptive"]["mae"].get("dnbr_10m")
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return {}
    accuracy = correct / total if total and total > 0 and correct is not None else None
    return {"dnbr_mae": finite_number(mae), "regime_accuracy": accuracy, "count": total}


def simulator_quality(status):
    return {
        "dnbr_mae": finite_number(status.get("mean_dnbr_mae")),
        "regime_accuracy": finite_number(status.get("regime_accuracy")),
        "count": finite_number(status.get("forecast_submissions")),
        "updated_at": datetime.now(MOSCOW).strftime("%H:%M:%S"),
    }


class ConsoleWorker(QThread):
    session = pyqtSignal(object)
    playback = pyqtSignal(bool)
    packet = pyqtSignal(object)
    history_ready = pyqtSignal(int, object)
    message = pyqtSignal(object)
    link = pyqtSignal(str, str)
    connected = pyqtSignal(bool)
    explanation_ready = pyqtSignal(int, object)
    details_ready = pyqtSignal(int, object)
    quality_ready = pyqtSignal(int, object)
    command_confirmed = pyqtSignal(object)

    def __init__(self, pack_path, reports_path, parent=None, simulator_interface=None, ornith_interface=None):
        super().__init__(parent)
        self.pack_path = pack_path
        self.reports_path = reports_path
        self.simulator_interface = simulator_interface
        self.ornith_interface = ornith_interface
        self.commands = Queue()
        self.source = "history"
        self.scenario = ALL_HISTORY
        self.generation = 0
        self.position = 0
        self.history_rate = 4
        self.playing = False
        self.next_tick = 0.0
        self.client = None
        self.ornith = None
        self.detail_ornith = None
        self.explanations = None
        self.virtual = None
        self.auto_sensor = True
        self.frame = None
        self.last_telemetry_error = None
        self.last_forecast_result = None
        self.quality_future = None
        self.next_quality_refresh = 0.0

    def post(self, action, *args):
        self.commands.put((action, args))

    def stop(self):
        self.requestInterruption()
        self.post("stop")

    def log(self, kind, text, step=None):
        self.message.emit({"time": datetime.now(MOSCOW).isoformat(timespec="seconds"),
                           "step": step, "kind": kind, "text": text})

    def run(self):
        self.quality_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="metrics")
        try:
            self.base_pipeline, _ = load_pipeline(self.pack_path, self.reports_path / "model_registry.json")
            self.samples = read_samples(self.pack_path / "data" / "historical_regimes_validation.csv",
                                        self.base_pipeline.routes)
            self.open_history(ALL_HISTORY)
            handlers = {
                "history": self.open_history, "connect": self.open_live, "seek": self.seek_history,
                "playing": self.set_playing, "speed": self.set_speed,
                "scenario": self.set_scenario, "control": self.send_control,
                "auto_sensor": self.set_auto_sensor,
                "explain_details": self.request_details,
            }
            while not self.isInterruptionRequested():
                self.poll_quality()
                if self.ornith:
                    self.poll_ornith()
                if self.detail_ornith:
                    self.poll_detail_ornith()
                delay = 0.12
                if self.playing:
                    delay = max(0.0, min(delay, self.next_tick - time.monotonic()))
                try:
                    action, args = self.commands.get(timeout=delay)
                except Empty:
                    if self.playing and time.monotonic() >= self.next_tick:
                        self.tick()
                    continue
                if action == "stop":
                    break
                handlers[action](*args)
        except (OSError, ValueError, KeyError) as exc:
            self.log("error", f"Не удалось запустить источник данных. {exc}")
            self.link.emit("error", "Источник недоступен")
        finally:
            self.quality_executor.shutdown(wait=False, cancel_futures=True)
            self.close_ornith()

    def close_ornith(self):
        for worker in (self.ornith, self.detail_ornith):
            if worker:
                worker.close(wait=False)
        self.ornith = None
        self.detail_ornith = None

    def poll_quality(self):
        if self.quality_future:
            generation, future = self.quality_future
            if not future.done():
                return
            self.quality_future = None
            if self.source == "live" and generation == self.generation:
                try:
                    status = check_response(future.result())
                except IO_ERRORS:
                    self.quality_ready.emit(generation, None)
                else:
                    self.quality_ready.emit(generation, simulator_quality(status))
                self.next_quality_refresh = time.monotonic() + QUALITY_REFRESH_INTERVAL

        if self.source == "live" and self.playing and time.monotonic() >= self.next_quality_refresh:
            self.quality_future = self.generation, self.quality_executor.submit(self.client.get_status)

    def start_session(self, source, scenario, total):
        self.generation += 1
        self.source = source
        self.scenario = scenario
        self.position = 0
        self.next_quality_refresh = time.monotonic() + 0.8
        self.pipeline = ForecastPipeline(self.base_pipeline.models, self.base_pipeline.routes,
                                         self.base_pipeline.compute_features)
        event_id = self.explanations.event_id if self.explanations else 0
        self.explanations = ExplanationBuilder(self.base_pipeline.routes)
        self.explanations.event_id = event_id
        for worker in (self.ornith, self.detail_ornith):
            if worker:
                worker.offer(None)
        self.virtual = VirtualSensorPublisher()
        self.frame = None
        self.last_telemetry_error = None
        self.last_forecast_result = None
        self.emit_session(total)
        self.set_playing(False)

    def emit_session(self, total=0):
        self.session.emit({
            "source": self.source,
            "scenario": self.scenario,
            "generation": self.generation,
            "total": total,
            "ornith": self.ornith is not None,
        })

    def open_history(self, case):
        self.close_ornith()
        self.client = None
        samples = self.samples
        if case != ALL_HISTORY:
            samples = [sample for sample in self.samples if sample.regime == case]
        self.start_session("history", case, len(samples))
        self.history = []
        for position, sample in enumerate(samples, 1):
            if self.isInterruptionRequested():
                return
            frame = Telemetry(sample.raw["step_id"], sample.raw)
            snapshot = self.pipeline.process(frame)
            explanation = self.explanations.build(snapshot)
            self.history.append(FrameView(self.generation, frame, snapshot, explanation, position, len(samples)))
        self.history_ready.emit(self.generation, tuple(self.history))
        self.quality_ready.emit(self.generation, replay_quality(self.reports_path))
        self.link.emit("ready", "Исторические данные")
        self.log("info", dict(HISTORY_CASES)[case])
        self.tick_history()

    def open_live(self, key, with_ornith):
        self.link.emit("busy", "Подключение…")
        self.log("info", "Проверка связи с симулятором.")
        try:
            client_type = pack_module(self.pack_path, "npp_api_client").NPPAutomationClient
            client, status, frame, route = connect_simulator(client_type, key, self.simulator_interface)
            if missing_forecast_inputs(frame.raw):
                raise ValueError("В ответе симулятора отсутствуют поля, обязательные для прогноза.")
        except IO_ERRORS as exc:
            self.link.emit("warning", "Симулятор недоступен")
            self.log("error", error_text(exc))
            self.connected.emit(False)
            return

        self.close_ornith()
        self.client = client
        if route is not None:
            self.log("info", f"Симулятор отвечает через интерфейс {route}.")
        if with_ornith:
            ornith_interface = self.ornith_interface if self.ornith_interface is not None else route
            self.ornith = OrnithWorker(key, interface_index=ornith_interface)
            self.detail_ornith = OrnithWorker(key, interface_index=ornith_interface, detailed=True)
        self.auto_sensor = True
        reported = (frame.scenario or status.get("active_scenario") or status.get("scenario")
                    or status.get("scenario_mode"))
        scenario = reported if isinstance(reported, str) and reported in dict(LIVE_CASES) else None
        self.start_session("live", scenario, 0)
        self.quality_ready.emit(self.generation, simulator_quality(status))
        self.link.emit("ready", "Симулятор подключён")
        self.connected.emit(True)
        self.log("success", "Получена телеметрия симулятора.", frame.step)
        self.consume(frame)
        self.set_playing(True)
        self.next_tick = time.monotonic() + LIVE_POLL_INTERVAL

    def set_playing(self, value):
        if value and self.source == "history" and self.position >= len(self.history):
            self.open_history(self.scenario)
        self.playing = bool(value)
        self.next_tick = time.monotonic() if value else 0.0
        self.playback.emit(self.playing)

    def set_speed(self, rate):
        self.history_rate = rate

    def tick(self):
        interval = 1.0 / self.history_rate if self.source == "history" else LIVE_POLL_INTERVAL
        started = time.monotonic()
        if self.source == "history":
            self.tick_history()
        else:
            self.tick_live()
        self.next_tick = started + interval

    def seek_history(self, generation, index):
        if self.source == "history" and generation == self.generation and 0 <= index < len(self.history):
            self.set_playing(False)
            self.position = index + 1

    def tick_history(self):
        if self.position >= len(self.history):
            self.set_playing(False)
            return
        view = self.history[self.position]
        self.position += 1
        self.packet.emit(view)
        if view.snapshot.error:
            self.log("error", "Недостаточно достоверной телеметрии для прогноза.", view.frame.step)
        if self.position == len(self.history):
            self.set_playing(False)
            self.log("info", "Воспроизведение завершено.", view.frame.step)

    def tick_live(self):
        try:
            frame = from_api(check_response(self.client.get_telemetry()))
        except IO_ERRORS as exc:
            description = error_text(exc)
            if self.last_telemetry_error != description:
                self.log("error", description)
            self.last_telemetry_error = description
            self.link.emit("warning", "Телеметрия не обновляется")
            if getattr(exc, "code", None) in (401, 403):
                self.set_playing(False)
            return
        if self.last_telemetry_error:
            self.link.emit("ready", "Симулятор подключён")
            self.log("success", "Связь восстановлена.", frame.step)
            self.last_telemetry_error = None
        self.consume(frame)

    def consume(self, frame):
        snapshot = self.pipeline.process(frame)
        if snapshot.error == "stale_or_duplicate_step":
            return
        self.frame = frame
        explanation = self.explanations.build(snapshot)
        self.packet.emit(FrameView(self.generation, frame, snapshot, explanation, self.position, 0))
        if self.ornith:
            self.ornith.offer(explanation)
        if snapshot.error:
            self.log("error", "Недостаточно достоверной телеметрии для прогноза.", frame.step)
            return
        self.submit(frame, snapshot)

    def submit(self, frame, snapshot):
        command = self.virtual.choose(frame, snapshot) if self.auto_sensor else None
        if command is not None:
            last = self.virtual.last_command or {}
            changed = (last.get("enabled"), last.get("channel")) != (command["enabled"], command["channel"])
            try:
                self.virtual.send(self.client, command)
            except IO_ERRORS as exc:
                self.log("error", f"Виртуальный датчик. {error_text(exc)}", frame.step)
            else:
                if changed:
                    text = "Замещение датчика подтверждено." if command["enabled"] else "Замещение выключено."
                    self.log("success", text, frame.step)
        try:
            check_response(self.client.submit_forecast(**snapshot.submission))
        except IO_ERRORS as exc:
            result = error_text(exc)
            if self.last_forecast_result != result:
                self.log("error", f"Прогноз не принят. {result}", frame.step)
            self.last_forecast_result = result
        else:
            if self.last_forecast_result is not True:
                self.log("success", "Симулятор подтвердил приём прогноза.", frame.step)
            self.last_forecast_result = True

    def set_scenario(self, scenario):
        if self.source != "live" or not self.client:
            return
        try:
            check_response(self.client.set_scenario(scenario))
        except IO_ERRORS as exc:
            self.log("error", f"Сценарий не изменён. {error_text(exc)}")
            self.emit_session()
            return
        was_playing = self.playing
        self.start_session("live", scenario, 0)
        self.log("success", f"Сценарий: {dict(LIVE_CASES)[scenario]}.")
        self.tick_live()
        self.set_playing(was_playing)

    def send_control(self, payload):
        if self.source != "live" or not self.client:
            return
        step = self.frame.step if self.frame else None
        try:
            check_response(self.client.send_control(**payload))
        except IO_ERRORS as exc:
            self.log("error", f"Команда не подтверждена. {error_text(exc)}", step)
            self.command_confirmed.emit({"ok": False, "payload": payload})
            return
        action = payload.get("operating_mode_action")
        subject = ACTIONS[action] if action else ", ".join(CONTROL_LABELS[key] for key in payload)
        self.log("success", f"Подтверждено: {subject}.", step)
        self.command_confirmed.emit({"ok": True, "payload": payload})

    def set_auto_sensor(self, enabled):
        if self.source != "live" or not self.client:
            return
        self.auto_sensor = enabled
        if enabled:
            self.log("info", "Автоматическое замещение включено.")
            return
        self.log("info", "Автоматическое замещение приостановлено.")
        visible = self.frame.reported_virtual_sensor if self.frame else None
        active = visible or self.virtual.last_command or {}
        channel = active.get("channel")
        if active.get("enabled") is not True or channel not in ("pressure_primary", "pg_level"):
            return
        try:
            self.virtual.send(self.client, {"enabled": False, "channel": channel})
        except IO_ERRORS as exc:
            self.log("error", f"Выключение замещения не подтверждено. {error_text(exc)}")
        else:
            self.log("success", "Симулятор подтвердил выключение замещения.")

    def request_details(self, generation, explanation):
        if generation == self.generation and self.detail_ornith:
            self.detail_ornith.offer(explanation)

    def poll_detail_ornith(self):
        event = self.detail_ornith.poll()
        if not event or event["event"] == "ornith_discarded":
            return
        self.details_ready.emit(self.generation, event)
        if event["event"] == "ornith_explanation":
            self.log("success", "Получено развёрнутое пояснение Ornith.", event["step"])

    def poll_ornith(self):
        event = self.ornith.poll()
        if event and event["event"] == "ornith_explanation":
            self.explanation_ready.emit(self.generation, event)
        elif event and event["event"] == "ornith_error":
            self.log("warning", "Ornith недоступен. Используется локальное пояснение.", event["step"])
