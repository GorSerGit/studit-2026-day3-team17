import csv
from pathlib import Path

from PyQt5.QtCore import QSignalBlocker, pyqtSignal
from PyQt5.QtWidgets import (
    QCheckBox, QDoubleSpinBox, QFileDialog, QFrame, QGridLayout, QHeaderView,
    QMessageBox, QSpinBox, QWidget,
)

from ..pipeline import CAVITATION, CRISIS, MANEUVER, SENSOR, WEATHER
from .theme import DARK
from .widgets import horizontal, item, label, set_tone, table_widget, tool_button, vertical

RECOMMENDATIONS = {
    CRISIS: "По регламенту сценария требуется АЗ-5.",
    CAVITATION: "По регламенту сценария требуется превентивная разгрузка.",
    SENSOR: "Проверьте замещение недостоверных каналов.",
    WEATHER: "При ухудшении вакуума увеличьте ступень охлаждения по регламенту сценария.",
    MANEUVER: "Сверьте мощность с заданием сети перед коррекцией стержней и подачи воды.",
}
LOG_LABELS = {"info": "Событие", "success": "Принято", "warning": "Внимание", "error": "Ошибка"}


class ControlPane(QWidget):
    command = pyqtSignal(object)
    auto_sensor = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.live = False
        self.in_flight = False
        self.dirty = set()
        layout = vertical(self, (0, 0, 0, 0), 8)
        self.recommendation = label("—", "parameter", wrap=True)
        self.recommendation.setMinimumHeight(29)
        layout.addWidget(self.recommendation)

        self.rod = QDoubleSpinBox()
        self.rod.setRange(0, 100)
        self.rod.setDecimals(1)
        self.rod.setSuffix(" %")
        self.feed = QSpinBox()
        self.feed.setRange(-600, 600)
        self.feed.setSingleStep(10)
        self.feed.setSuffix(" т/ч")
        self.tower = QSpinBox()
        self.tower.setRange(1, 4)

        inputs = QGridLayout()
        inputs.setHorizontalSpacing(7)
        inputs.setVerticalSpacing(4)
        self.fields = {
            "rod_bank_pct": (self.rod, "Стержни"),
            "feedwater_flow_trim": (self.feed, "Поправка подачи воды"),
            "cooling_tower_stage": (self.tower, "Ступень градирен"),
        }
        for column, (key, (widget, title)) in enumerate(self.fields.items()):
            inputs.addWidget(label(title, "small"), 0, column)
            inputs.addWidget(widget, 1, column)
            inputs.setColumnStretch(column, 1)
            widget.setAccessibleName(title)
            widget.valueChanged.connect(lambda value, name=key: self.mark_dirty(name))
        self.apply_button = tool_button("Применить")
        self.apply_button.clicked.connect(self.apply_settings)
        inputs.addWidget(self.apply_button, 1, len(self.fields))
        layout.addLayout(inputs)

        operations = horizontal(spacing=7)
        self.hold = tool_button("Сохранять режим")
        self.derate = tool_button("Разгрузка")
        self.scram = tool_button("АЗ-5", "danger")
        for widget, action in ((self.hold, "HOLD"), (self.derate, "PREVENTIVE_DERATE"), (self.scram, "AZ5_SCRAM")):
            operations.addWidget(widget)
            widget.clicked.connect(lambda checked=False, code=action: self.apply_operation(code))
        operations.addStretch()
        layout.addLayout(operations)

        sensor = horizontal()
        self.virtual = QCheckBox("Автозамещение датчиков")
        self.virtual.setChecked(True)
        self.virtual.toggled.connect(self.auto_sensor.emit)
        sensor.addWidget(self.virtual)
        sensor.addStretch()
        layout.addLayout(sensor)
        self.availability = label("История. Команды доступны в симуляторе.", "small")
        layout.addWidget(self.availability)
        self.set_live(False)

    def set_live(self, enabled, history=True):
        self.live = enabled
        editable = enabled and not self.in_flight
        for widget, _ in self.fields.values():
            widget.setEnabled(editable)
        for widget in (self.hold, self.derate, self.scram, self.virtual):
            widget.setEnabled(editable)
        self.apply_button.setEnabled(editable and bool(self.dirty))

        if enabled:
            message = "Команды отправляются в конкурсный симулятор."
        elif history:
            message = "История. Команды доступны в симуляторе."
        else:
            message = "Ожидание достоверной телеметрии."
        self.availability.setText(message)

    def mark_dirty(self, name):
        if self.live:
            self.dirty.add(name)
            self.apply_button.setEnabled(not self.in_flight)

    def reset(self, reset_sensor=False):
        self.dirty.clear()
        self.in_flight = False
        if reset_sensor:
            with QSignalBlocker(self.virtual):
                self.virtual.setChecked(True)
        self.recommendation.setText("—")
        set_tone(self.recommendation, "unknown")

    def render(self, view):
        snap = view.snapshot
        if snap.error:
            self.recommendation.setText("Ожидание достоверной телеметрии.")
            set_tone(self.recommendation, "warning")
            return
        code = CRISIS if snap.assessment.get("primary") == "critical" else snap.regime
        self.recommendation.setText(RECOMMENDATIONS.get(code, "Сохранять текущий режим."))
        tone = "warning" if code in RECOMMENDATIONS else "normal"
        set_tone(self.recommendation, "critical" if code == CRISIS else tone)
        for key, actual in (("rod_bank_pct", view.frame.raw.get("rod_bank_pct")),
                            ("cooling_tower_stage", view.frame.cooling_tower_stage)):
            widget = self.fields[key][0]
            if key not in self.dirty and not widget.hasFocus() and actual is not None:
                with QSignalBlocker(widget):
                    widget.setValue(actual)

    def apply_settings(self):
        if self.live and self.dirty and not self.in_flight:
            values = {key: self.fields[key][0].value() for key in self.fields if key in self.dirty}
            self.command.emit(values)

    def apply_operation(self, code):
        if not self.live or self.in_flight:
            return
        if code == "AZ5_SCRAM":
            choice = QMessageBox.question(self, "Подтверждение АЗ-5",
                                          "Отправить команду АЗ-5 конкурсному симулятору?",
                                          QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if choice != QMessageBox.Yes:
                return
        self.command.emit({"operating_mode_action": code})

    def command_finished(self, result):
        self.in_flight = False
        if result["ok"]:
            for key, value in result["payload"].items():
                if key in self.dirty and self.fields[key][0].value() == value:
                    self.dirty.discard(key)


class LogPane(QWidget):
    exported = pyqtSignal(str)

    def __init__(self, reports_path):
        super().__init__()
        self.theme = DARK
        self.reports_path = Path(reports_path)
        self.entries = []
        layout = vertical(self, (0, 0, 0, 0), 7)
        header = horizontal()
        header.addWidget(label("Журнал событий", "parameter"))
        header.addStretch()
        self.save = tool_button("Экспорт CSV")
        self.save.setEnabled(False)
        self.save.clicked.connect(self.export)
        header.addWidget(self.save)
        layout.addLayout(header)
        self.table = table_widget()
        self.table.setColumnCount(3)
        self.table.setHorizontalHeaderLabels(("Время", "Шаг", "Событие"))
        columns = self.table.horizontalHeader()
        columns.setSectionResizeMode(0, QHeaderView.Fixed)
        columns.setSectionResizeMode(1, QHeaderView.Fixed)
        columns.setSectionResizeMode(2, QHeaderView.Stretch)
        self.table.setColumnWidth(0, 75)
        self.table.setColumnWidth(1, 59)
        self.table.setMinimumHeight(130)
        layout.addWidget(self.table, 1)

    def event_item(self, entry):
        colors = {"success": self.theme.green, "warning": self.theme.amber, "error": self.theme.red}
        message = entry["text"]
        return item(message, tooltip=message, color=colors.get(entry["kind"]))

    def append(self, entry):
        self.entries.append(entry)
        row = self.table.rowCount()
        if row >= 400:
            self.table.removeRow(0)
            row -= 1
        self.table.insertRow(row)
        time = entry["time"][11:19]
        step = str(entry["step"]) if entry["step"] is not None else "—"
        self.table.setItem(row, 0, item(time))
        self.table.setItem(row, 1, item(step, right=True))
        self.table.setItem(row, 2, self.event_item(entry))
        self.table.scrollToBottom()
        self.save.setEnabled(True)

    def set_theme(self, theme):
        self.theme = theme
        visible_count = self.table.rowCount()
        first_visible = len(self.entries) - visible_count
        for row, entry in enumerate(self.entries[first_visible:]):
            self.table.setItem(row, 2, self.event_item(entry))

    def write_csv(self, path):
        with Path(path).open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle, delimiter=";")
            writer.writerow(("Время (МСК)", "Шаг", "Тип", "Событие"))
            writer.writerows((row["time"], row["step"], LOG_LABELS.get(row["kind"], row["kind"]), row["text"])
                             for row in self.entries)

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Экспорт журнала",
                                              str(self.reports_path / "operator_log.csv"), "CSV (*.csv)")
        if not path:
            return
        try:
            self.write_csv(path)
        except OSError as exc:
            QMessageBox.warning(self, "Экспорт журнала", f"Не удалось сохранить журнал.\n{exc}")
        else:
            self.exported.emit(path)


class ActionsPane(QFrame):
    def __init__(self, reports_path):
        super().__init__()
        self.setProperty("role", "panel")
        layout = vertical(self, (14, 11, 14, 12), 8)
        layout.addWidget(label("Управление и журнал", "section"))
        columns = horizontal(spacing=16)
        self.controls = ControlPane()
        self.log = LogPane(reports_path)
        columns.addWidget(self.controls, 5)
        columns.addWidget(self.log, 7)
        layout.addLayout(columns)
