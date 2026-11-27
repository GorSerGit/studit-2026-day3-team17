import ctypes
import os
import sys
from datetime import datetime
from pathlib import Path

import PyQt5
from PyQt5.QtCore import QCoreApplication, QSignalBlocker, Qt, QTimer
from PyQt5.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QFrame, QLineEdit,
    QMainWindow, QScrollArea, QWidget,
)

from ..explanations import expand_explanation
from .actions import ActionsPane
from .details import ExplanationDialog
from .theme import DARK, LIGHT, apply_theme
from .widgets import (
    FocusPane, ForecastPane, SelectBox, StatusPane, horizontal, label, mode_name,
    model_name, set_tone, tool_button, vertical,
)
from .worker import ALL_HISTORY, HISTORY_CASES, LIVE_CASES, MOSCOW, ConsoleWorker

PLOT_WINDOW = 100


class ConnectionDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Подключение к симулятору")
        self.setMinimumWidth(370)
        layout = vertical(self, (16, 14, 16, 14), 9)
        layout.addWidget(label("Ключ команды", "parameter"))
        self.key = QLineEdit(os.getenv("STUDIT_API_KEY", "").strip())
        self.key.setEchoMode(QLineEdit.Password)
        self.key.setPlaceholderText("Введите ключ команды")
        self.key.setAccessibleName("Ключ команды")
        layout.addWidget(self.key)
        self.ornith = QCheckBox("Пояснения Ornith")
        self.ornith.setChecked(True)
        layout.addWidget(self.ornith)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        confirm = buttons.button(QDialogButtonBox.Ok)
        confirm.setText("Подключить")
        confirm.setProperty("variant", "primary")
        buttons.button(QDialogButtonBox.Cancel).setText("Отмена")
        confirm.setEnabled(bool(self.key.text().strip()))
        self.key.textChanged.connect(lambda value: confirm.setEnabled(bool(value.strip())))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class ConsoleWindow(QMainWindow):
    def __init__(self, pack_path, reports_path, simulator_interface=None, ornith_interface=None):
        super().__init__()
        self.setWindowTitle("АтомИнтеллект · Пульт энергоблока")
        self.resize(1380, 900)
        self.setMinimumSize(872, 594)
        self.theme = DARK
        self.closing = False
        self.source_mode = "history"
        self.scenario = ALL_HISTORY
        self.generation = None
        self.link_state = "busy"
        self.connecting = False
        self.scenario_pending = False
        self.playing = False
        self.view = None
        self.plot_history = []
        self.timeline_events = {}
        self.selected_index = None
        self.latest_index = None
        self.reviewing = False
        self.explanation_event = None
        self.ornith_answers = {}
        self.ornith_details = {}
        self.ornith_active = False
        self.detail_dialog = None
        self.last_mode = None
        self.last_model = None
        self.last_faults = None

        main = QWidget()
        main.setObjectName("dashboard")
        layout = vertical(main, (22, 16, 22, 4), 10)
        layout.addLayout(self.make_header())
        layout.addLayout(self.make_toolbar())

        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        contents = QWidget()
        contents.setObjectName("scrollBody")
        body = vertical(contents, (0, 0, 0, 2), 10)
        self.status_panel = StatusPane()
        self.forecast_panel = ForecastPane()
        self.focus_panel = FocusPane()
        self.actions_panel = ActionsPane(reports_path)
        body.addWidget(self.status_panel)
        middle = horizontal(spacing=10)
        middle.addWidget(self.forecast_panel, 7)
        middle.addWidget(self.focus_panel, 5)
        body.addLayout(middle, 1)
        body.addWidget(self.actions_panel)
        scroll.setWidget(contents)
        layout.addWidget(scroll, 1)
        self.setCentralWidget(main)
        self.statusBar().setSizeGripEnabled(False)

        self.worker = ConsoleWorker(pack_path, reports_path, self, simulator_interface, ornith_interface)
        self.worker.session.connect(self.on_session)
        self.worker.playback.connect(self.on_playback)
        self.worker.packet.connect(self.on_packet)
        self.worker.history_ready.connect(self.on_history_ready)
        self.worker.message.connect(self.add_log)
        self.worker.link.connect(self.on_link)
        self.worker.connected.connect(self.on_connected)
        self.worker.explanation_ready.connect(self.on_ornith)
        self.worker.details_ready.connect(self.on_details_ready)
        self.worker.quality_ready.connect(self.on_quality)
        self.worker.command_confirmed.connect(self.on_command_finished)
        self.worker.finished.connect(self.on_worker_stopped)

        self.source.activated.connect(self.select_source)
        self.cases.activated.connect(self.select_case)
        self.play.clicked.connect(self.toggle_playback)
        self.restart.clicked.connect(lambda: self.worker.post("history", self.scenario))
        self.rate.activated.connect(lambda: self.worker.post("speed", self.rate.currentData()))
        self.theme_button.clicked.connect(self.toggle_theme)
        self.forecast_panel.details_button.clicked.connect(self.show_details)
        self.forecast_panel.frame_selected.connect(self.select_timeline_frame)
        self.forecast_panel.page_requested.connect(self.page_timeline)
        self.forecast_panel.follow_requested.connect(self.follow_current_frame)
        self.actions_panel.controls.command.connect(self.send_control)
        self.actions_panel.controls.auto_sensor.connect(lambda enabled: self.worker.post("auto_sensor", enabled))
        self.actions_panel.log.exported.connect(lambda path: self.statusBar().showMessage("Журнал сохранён.", 3500))

        self.apply_theme()
        self.fill_cases("history", ALL_HISTORY)
        self.set_transport_state()
        self.worker.start()

    def make_header(self):
        header = horizontal(spacing=12)
        title = label("Пульт энергоблока", "title")
        header.addWidget(title)
        header.addStretch()
        self.connection = label("Загрузка…", "pill")
        set_tone(self.connection, "busy")
        header.addWidget(self.connection)
        self.theme_button = tool_button("Светлая тема")
        self.theme_button.setAccessibleName("Переключить цветовую тему")
        header.addWidget(self.theme_button)
        return header

    def make_toolbar(self):
        controls = horizontal(spacing=8)
        self.source = SelectBox()
        self.source.setAccessibleName("Источник телеметрии")
        self.source.addItem("История", "history")
        self.source.addItem("Симулятор", "live")
        self.source.setMinimumWidth(116)
        controls.addWidget(self.source)
        self.cases = SelectBox()
        self.cases.setAccessibleName("Сценарий")
        self.cases.setMinimumWidth(216)
        controls.addWidget(self.cases)
        self.play = tool_button("Пуск", "primary")
        self.play.setMinimumWidth(82)
        controls.addWidget(self.play)
        self.restart = tool_button("Сначала")
        controls.addWidget(self.restart)
        self.rate = SelectBox()
        self.rate.setAccessibleName("Скорость воспроизведения")
        for value in (1, 4, 12, 24):
            self.rate.addItem(f"{value}×", value)
        self.rate.setCurrentIndex(1)
        self.rate.setToolTip("Кадров в секунду при воспроизведении истории")
        self.rate.setMinimumWidth(68)
        controls.addWidget(self.rate)
        controls.addStretch()
        self.position = label("Шаг  —", "small")
        controls.addWidget(self.position)
        return controls

    def apply_theme(self):
        app = QApplication.instance()
        apply_theme(app, self.theme)
        self.forecast_panel.plot.set_theme(self.theme)
        self.actions_panel.log.set_theme(self.theme)
        self.theme_button.setText("Светлая тема" if self.theme is DARK else "Тёмная тема")
        if app.platformName() == "windows":
            value = ctypes.c_int(int(self.theme is DARK))
            try:
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    ctypes.c_void_p(int(self.winId())), 20, ctypes.byref(value), ctypes.sizeof(value)
                )
            except (AttributeError, OSError):
                pass

    def toggle_theme(self):
        self.theme = LIGHT if self.theme is DARK else DARK
        self.apply_theme()

    def fill_cases(self, source, case):
        options = LIVE_CASES if source == "live" else HISTORY_CASES
        with QSignalBlocker(self.cases):
            self.cases.clear()
            if case is None:
                self.cases.addItem("Текущий сценарий", None)
            for key, title in options:
                self.cases.addItem(title, key)
            self.cases.setCurrentIndex(max(0, self.cases.findData(case)))

    def select_source(self):
        requested = self.source.currentData()
        if requested == self.source_mode:
            return
        if requested == "history":
            self.worker.post("history", ALL_HISTORY)
            return
        dialog = ConnectionDialog(self)
        if dialog.exec_() != QDialog.Accepted:
            self.restore_source_choice()
            return
        self.connecting = True
        self.set_transport_state()
        self.worker.post("connect", dialog.key.text().strip(), dialog.ornith.isChecked())

    def select_case(self):
        case = self.cases.currentData()
        if case is None or case == self.scenario:
            return
        if self.source_mode == "history":
            self.worker.post("history", case)
        else:
            self.scenario_pending = True
            self.set_transport_state()
            self.worker.post("scenario", case)

    def restore_source_choice(self):
        with QSignalBlocker(self.source):
            self.source.setCurrentIndex(self.source.findData(self.source_mode))

    def on_connected(self):
        self.connecting = False
        self.restore_source_choice()
        self.set_transport_state()

    def on_session(self, session):
        source, case = session["source"], session["scenario"]
        fresh = session["generation"] != self.generation
        source_changed = source != self.source_mode
        self.scenario_pending = False
        self.source_mode, self.scenario = source, case
        self.ornith_active = session.get("ornith", False)
        self.generation = session["generation"]
        self.restore_source_choice()
        self.fill_cases(source, case)
        if fresh:
            self.discard_details()
            self.view = None
            self.position.setText("Шаг  —")
            if source_changed or source == "history":
                self.plot_history.clear()
                self.timeline_events.clear()
                self.forecast_panel.clear_events()
                self.ornith_answers.clear()
                self.ornith_details.clear()
            self.selected_index = None
            self.latest_index = None
            self.reviewing = False
            self.explanation_event = None
            self.last_mode = self.last_model = self.last_faults = None
            self.status_panel.clear()
            self.forecast_panel.clear()
            self.forecast_panel.quality.set_source(source)
            self.focus_panel.set_view(None)
            self.actions_panel.controls.reset(reset_sensor=source_changed)
        self.set_transport_state()

    def set_transport_state(self):
        initialized = self.generation is not None and not self.closing
        history = self.source_mode == "history"
        self.source.setEnabled(initialized and not self.connecting)
        self.cases.setEnabled(initialized and not self.connecting and not self.scenario_pending)
        self.play.setEnabled(initialized and not self.connecting and not self.scenario_pending)
        self.restart.setVisible(history)
        self.restart.setEnabled(initialized and not self.connecting)
        self.rate.setVisible(history)
        self.rate.setEnabled(initialized and not self.connecting)
        self.update_controls()

    def update_controls(self):
        live = self.source_mode == "live"
        can_send = (
            live and not self.reviewing and self.link_state == "ready"
            and self.view is not None and not self.view.snapshot.error
        )
        self.actions_panel.controls.set_live(can_send and not self.closing and not self.scenario_pending,
                                             history=not live)

    def on_link(self, tone, text):
        self.link_state = tone
        self.connection.setText(text)
        set_tone(self.connection, tone)
        self.update_controls()

    def on_playback(self, playing):
        self.playing = playing
        self.play.setText("Пауза" if playing else "Пуск")

    def toggle_playback(self):
        if self.reviewing:
            self.follow_current_frame()
            if not self.playing or self.source_mode == "history":
                self.worker.post("playing", True)
        else:
            self.worker.post("playing", not self.playing)

    def on_history_ready(self, generation, views):
        if generation != self.generation:
            return
        self.plot_history = list(views)
        for index in range(len(views)):
            self.mark_event(index)

    def mark_event(self, index):
        previous = self.plot_history[index - 1].snapshot if index else None
        current = self.plot_history[index].snapshot
        changes = []
        if previous:
            if previous.regime and current.regime and previous.regime != current.regime:
                changes.append(mode_name(current.regime))
            if (previous.active_model_id and current.active_model_id
                    and previous.active_model_id != current.active_model_id):
                changes.append(model_name(current.active_model_id))
        if current.sensors:
            previous_sensors = previous.sensors if previous else {}
            failed_before = {key for key, state in previous_sensors.items() if state["fault"]}
            failed_now = {key for key, state in current.sensors.items() if state["fault"]}
            if failed_now - failed_before:
                changes.insert(0, "Отказ датчика")
            if failed_before - failed_now:
                changes.insert(0, "Восстановление датчика")
            if any(current.sensors[key]["fault"] == "missing" and previous_sensors[key]["fault"] != "missing"
                   for key in failed_now & failed_before):
                changes.insert(0, "Пропуск показаний")
        if changes:
            title = f"{current.step} · {changes[0]}"
            details = f"{current.step} · " + " / ".join(changes)
            self.timeline_events[index] = details
            self.forecast_panel.add_event(index, title, details)

    def on_packet(self, view):
        if view.generation != self.generation:
            return
        if self.source_mode == "live":
            self.plot_history.append(view)
            self.latest_index = len(self.plot_history) - 1
            self.mark_event(self.latest_index)
            self.actions_panel.controls.render(view)
        elif not self.reviewing:
            self.latest_index = view.position - 1

        if view.snapshot.forecast and (self.source_mode == "live" or not self.reviewing):
            self.log_transitions(view)
        if self.reviewing:
            self.draw_timeline()
        elif self.latest_index is not None:
            self.show_timeline_frame(self.latest_index)

    def select_timeline_frame(self, index):
        if not 0 <= index < len(self.plot_history):
            return
        if index != self.selected_index:
            self.discard_details()
        self.reviewing = True
        if self.source_mode == "history":
            self.latest_index = index
            self.worker.post("seek", self.generation, index)
        self.show_timeline_frame(index)

    def page_timeline(self, direction):
        if self.selected_index is not None:
            index = self.selected_index + direction * (PLOT_WINDOW // 2)
            self.select_timeline_frame(max(0, min(index, len(self.plot_history) - 1)))

    def follow_current_frame(self):
        self.reviewing = False
        if self.latest_index is not None:
            if self.latest_index != self.selected_index:
                self.discard_details()
            self.show_timeline_frame(self.latest_index)

    def draw_timeline(self):
        count = len(self.plot_history)
        start = max(0, min(self.selected_index - PLOT_WINDOW // 2, count - PLOT_WINDOW))
        self.forecast_panel.show_timeline(
            self.plot_history[start:start + PLOT_WINDOW], self.selected_index, start,
            count, self.timeline_events, reviewing_live=self.reviewing and self.source_mode == "live",
        )

    def show_timeline_frame(self, index):
        self.selected_index = index
        view = self.plot_history[index]
        self.view = view
        snap = view.snapshot
        position = f"Шаг  {snap.step}"
        if view.total:
            position += f"   ·   Кадр {view.position}/{view.total}"
        elif self.reviewing:
            position += "   ·   Просмотр истории"
        self.position.setText(position)
        self.status_panel.render(view)
        self.focus_panel.set_view(view)
        if self.source_mode == "history":
            self.actions_panel.controls.render(view)
        explanation = view.explanation
        self.explanation_event = explanation.event_id if explanation else None
        remote_text = self.ornith_answers.get(self.explanation_event)
        local_text = explanation.local_text() if explanation else None
        self.forecast_panel.render(snap, remote_text or local_text, ornith=remote_text is not None)
        self.forecast_panel.details_button.setVisible(bool(explanation and (explanation.wants_ornith or self.reviewing)))
        self.draw_timeline()
        self.update_controls()

    def log_transitions(self, view):
        snap = view.snapshot
        if snap.regime != self.last_mode or snap.active_model_id != self.last_model:
            prefix = "Режим и модель" if self.last_mode else "Определён режим"
            self.log("info", f"{prefix}  ·  {mode_name(snap.regime)}. {model_name(snap.active_model_id)}.", snap.step)
            self.last_mode, self.last_model = snap.regime, snap.active_model_id
        failures = tuple(name for name, value in snap.sensors.items() if value["fault"])
        if failures != self.last_faults and (failures or self.last_faults):
            substitutions = sum(state["restored"] is not None for state in snap.sensors.values())
            if failures:
                info = f"Недостоверных каналов  {len(failures)}. Восстановлено  {substitutions}."
            else:
                info = "Показания датчиков снова согласованы."
            self.log("warning" if failures else "success", info, snap.step)
        self.last_faults = failures

    def on_quality(self, generation, metrics):
        if generation == self.generation:
            self.forecast_panel.quality.show_metrics(metrics)

    def on_ornith(self, generation, event):
        if generation != self.generation:
            return
        self.ornith_answers[event["event_id"]] = event["text"]
        if event["event_id"] == self.explanation_event:
            self.forecast_panel.set_explanation(event["text"], ornith=True)
        self.log("success", "Получено пояснение Ornith.", event["step"])

    def discard_details(self):
        if self.detail_dialog:
            self.detail_dialog.close()
            self.detail_dialog.deleteLater()
            self.detail_dialog = None

    def show_details(self):
        if not self.view or not self.view.explanation:
            return
        explanation = self.view.explanation
        key = explanation.event_id, explanation.step
        dialog = self.detail_dialog
        if dialog is None or (dialog.explanation.event_id, dialog.explanation.step) != key:
            self.discard_details()
            expanded = expand_explanation(self.view.snapshot, explanation)
            request_ornith = self.ornith_active and explanation.wants_ornith
            self.detail_dialog = ExplanationDialog(
                self.generation, self.view.snapshot.regime, expanded, request_ornith, self
            )
            if key in self.ornith_details:
                self.detail_dialog.set_ornith_result(self.ornith_details[key])
            elif request_ornith:
                self.worker.post("explain_details", self.generation, expanded)
        self.detail_dialog.show()
        self.detail_dialog.raise_()
        self.detail_dialog.activateWindow()

    def on_details_ready(self, generation, event):
        if generation != self.generation:
            return
        key = event["event_id"], event["step"]
        self.ornith_details[key] = event
        dialog = self.detail_dialog
        if dialog and (dialog.explanation.event_id, dialog.explanation.step) == key:
            dialog.set_ornith_result(event)

    def send_control(self, payload):
        self.actions_panel.controls.in_flight = True
        self.update_controls()
        self.worker.post("control", payload)

    def on_command_finished(self, result):
        self.actions_panel.controls.command_finished(result)
        self.update_controls()

    def log(self, kind, text, step=None):
        self.add_log({"time": datetime.now(MOSCOW).isoformat(timespec="seconds"),
                      "step": step, "kind": kind, "text": text})

    def add_log(self, entry):
        self.actions_panel.log.append(entry)
        if entry["kind"] == "error":
            self.statusBar().showMessage(entry["text"], 7000)

    def on_worker_stopped(self):
        if self.closing:
            QTimer.singleShot(0, self.close)
        else:
            self.generation = None
            self.set_transport_state()

    def closeEvent(self, event):
        if self.worker.isRunning():
            event.ignore()
            if not self.closing:
                self.closing = True
                self.discard_details()
                self.set_transport_state()
                self.statusBar().showMessage("Завершение работы…")
                self.worker.stop()
        else:
            event.accept()


def create_application(arguments):
    plugin_path = Path(PyQt5.__file__).resolve().parent / "Qt5" / "plugins"
    if plugin_path.is_dir():
        QCoreApplication.addLibraryPath(str(plugin_path))
    app = QApplication(arguments)
    app.setApplicationName("Пульт энергоблока")
    app.setStyle("Fusion")
    return app


def launch(pack_path, reports_path, simulator_interface=None, ornith_interface=None):
    app = create_application([sys.argv[0]])
    window = ConsoleWindow(pack_path, reports_path, simulator_interface, ornith_interface)
    window.show()
    return app.exec_()
