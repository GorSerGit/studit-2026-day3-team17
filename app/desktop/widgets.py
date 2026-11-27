from PyQt5.QtCore import QPointF, QRectF, QSignalBlocker, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt5.QtWidgets import (
    QAbstractItemView, QButtonGroup, QComboBox, QFrame, QHBoxLayout, QHeaderView,
    QLabel, QPushButton, QSlider, QStyle, QStyleOptionSlider, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from ..explanations import MODEL_LABELS, REGIME_LABELS, SENSOR_FAULT_LABELS
from ..pipeline import MANEUVER, SENSOR, WEATHER
from .theme import DARK, refresh

METRICS = {
    "dnbr_10m": ("DNBR", 3, "", 0.035),
    "core_temp_out_10m": ("Температура на выходе", 1, "°C", 0.6),
    "condenser_vacuum_10m": ("Вакуум конденсатора", 2, "кПа", 0.18),
}
TONES = {"normal": "Норма", "warning": "Внимание", "critical": "Предаварийный",
         "scram": "Авария АЗ-5", "unknown": "Нет данных"}
FOCUS_CASES = {
    "auto": "По состоянию блока",
    "primary": "Первый контур",
    "secondary": "Парогенераторы",
    "grid": "Мощность и сеть",
    "weather": "Охлаждение и погода",
    "sensors": "Датчики",
}
FOCUS_BY_REGIME = {WEATHER: "weather", MANEUVER: "grid", SENSOR: "sensors"}


def name(value, fallback="—"):
    return value[:1].upper() + value[1:] if value else fallback


def mode_name(value):
    return name(REGIME_LABELS.get(value))


def model_name(value):
    return name(MODEL_LABELS.get(value, value))


def number(value, places=1, unit=""):
    if value is None:
        return "—"
    text = f"{value:,.{places}f}".replace(",", " ").replace(".", ",")
    return f"{text} {unit}" if unit else text


def label(text="", role=None, wrap=False):
    widget = QLabel(text)
    widget.setTextFormat(Qt.PlainText)
    if role:
        widget.setProperty("role", role)
    widget.setWordWrap(wrap)
    return widget


def tool_button(text, variant=None):
    widget = QPushButton(text)
    if variant:
        widget.setProperty("variant", variant)
    return widget


class SelectBox(QComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(self.palette().windowText().color(), 1.35))
        x, y = self.width() - 13, self.height() / 2
        painter.drawLine(QPointF(x - 4, y - 2), QPointF(x, y + 2))
        painter.drawLine(QPointF(x, y + 2), QPointF(x + 4, y - 2))
        painter.end()


def vertical(widget, margins=(14, 13, 14, 13), spacing=9):
    layout = QVBoxLayout(widget)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def horizontal(margins=(0, 0, 0, 0), spacing=9):
    layout = QHBoxLayout()
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def set_tone(widget, tone):
    if widget.property("tone") != tone:
        widget.setProperty("tone", tone)
        refresh(widget)


class StatusCard(QFrame):
    def __init__(self, title):
        super().__init__()
        self.setProperty("role", "inset")
        layout = vertical(self, (11, 7, 11, 7), 3)
        layout.addWidget(label(title, "small"))
        self.state = label("Нет данных", "indicator")
        self.detail = label("—", "small")
        layout.addWidget(self.state)
        layout.addWidget(self.detail)
        self.set_value("unknown", "—")

    def set_value(self, state, detail):
        self.state.setText(TONES.get(state, TONES["unknown"]))
        set_tone(self.state, "critical" if state == "scram" else state)
        self.detail.setText(detail)


class StatusPane(QFrame):
    def __init__(self):
        super().__init__()
        self.setProperty("role", "panel")
        layout = vertical(self, (14, 11, 14, 12), 9)
        header = horizontal()
        header.addWidget(label("Состояние энергоблока", "section"))
        header.addStretch()
        self.mode = label("—", "mode")
        self.current = label("Текущий DNBR  —", "small")
        self.current.setToolTip("Отдельное значение текущего DNBR есть только при наличии его в телеметрии.")
        header.addWidget(self.mode)
        header.addWidget(self.current)
        layout.addLayout(header)
        cards = horizontal(spacing=8)
        self.cards = {
            "primary": StatusCard("Первый контур"),
            "secondary": StatusCard("Второй контур"),
            "turbine": StatusCard("Турбина и охлаждение"),
            "sensors": StatusCard("Достоверность датчиков"),
        }
        for card in self.cards.values():
            cards.addWidget(card, 1)
        layout.addLayout(cards)

    def render(self, view):
        snapshot = view.snapshot
        self.mode.setText(mode_name(snapshot.regime))
        current = snapshot.assessment.get("current_dnbr")
        self.current.setText("Текущий DNBR  " + number(current, 3))
        features, sensors = snapshot.features, snapshot.sensors
        sg = sensors.get("pg_level", {})
        sg_level = sg.get("restored") if sg.get("fault") else sg.get("raw")
        failed = sum(bool(state["fault"]) for state in sensors.values())
        sensor_detail = "Показания согласованы"
        if failed:
            sensor_detail = "Недостоверный канал" if failed == 1 else f"Недостоверных каналов  {failed}"
        elif SENSOR in snapshot.flags:
            sensor_detail = "Невязка показаний"
        details = {
            "primary": "Вибрация  " + number(features.get("mcp_vibration_mm_s"), 1, "мм/с"),
            "secondary": "Уровень ПГ  " + number(sg_level, 1, "мм"),
            "turbine": "Вакуум  " + number(features.get("condenser_vacuum_kpa"), 2, "кПа"),
            "sensors": sensor_detail if sensors else "—",
        }
        for key, card in self.cards.items():
            card.set_value(snapshot.assessment.get(key, "unknown"), details[key] if features else "—")

    def clear(self):
        self.mode.setText("—")
        self.current.setText("Текущий DNBR  —")
        for card in self.cards.values():
            card.set_value("unknown", "—")


class ForecastMetric(QPushButton):
    chosen = pyqtSignal(str)

    def __init__(self, target):
        super().__init__()
        self.target = target
        self.setCheckable(True)
        self.setProperty("variant", "metric")
        layout = vertical(self, (10, 5, 10, 5), 1)
        title, _, _, _ = METRICS[target]
        self.caption = label(title, "small")
        self.value = label("—", "metric")
        for widget in (self.caption, self.value):
            widget.setAttribute(Qt.WA_TransparentForMouseEvents)
            layout.addWidget(widget)
        self.clicked.connect(lambda: self.chosen.emit(self.target))
        self.set_value(None)

    def set_value(self, value):
        title, places, unit, _ = METRICS[self.target]
        value_text = number(value, places, unit)
        self.value.setText(value_text)
        self.setAccessibleName(f"{title}, {value_text}. Показать график.")


class TimelineSlider(QSlider):
    def select_at(self, x):
        option = QStyleOptionSlider()
        self.initStyleOption(option)
        style = self.style()
        groove = style.subControlRect(QStyle.CC_Slider, option, QStyle.SC_SliderGroove, self)
        handle = style.subControlRect(QStyle.CC_Slider, option, QStyle.SC_SliderHandle, self)
        value = QStyle.sliderValueFromPosition(
            self.minimum(), self.maximum(), x - groove.x() - handle.width() // 2,
            max(1, groove.width() - handle.width()), option.upsideDown,
        )
        self.setValue(value)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.setFocus(Qt.MouseFocusReason)
            self.select_at(event.x())
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.LeftButton:
            self.select_at(event.x())
            event.accept()
        else:
            super().mouseMoveEvent(event)


class ForecastPlot(QWidget):
    frame_selected = pyqtSignal(int)

    def __init__(self):
        super().__init__()
        self.target = next(iter(METRICS))
        self.theme = DARK
        self.points = []
        self.selected = None
        self.start_index = 0
        self.setMinimumHeight(135)
        self.setAccessibleName("История прогнозов")
        self.setToolTip("Нажмите на график или на шаг под ним, чтобы открыть кадр.")

    def set_theme(self, theme):
        self.theme = theme
        self.update()

    def set_data(self, frames, target, selected=None, start_index=0, events=()):
        self.target = target
        self.selected = selected
        self.start_index = start_index
        self.points = [
            (view.frame.step, (view.snapshot.forecast or {}).get(target), view.generation, index in events)
            for index, view in enumerate(frames, start_index)
        ]
        self.update()

    def plot_rect(self):
        return QRectF(59, 12, self.width() - 76, self.height() - 41)

    def mousePressEvent(self, event):
        plot = self.plot_rect()
        if event.button() == Qt.LeftButton and self.points and plot.width() > 0:
            fraction = min(1, max(0, (event.x() - plot.left()) / plot.width()))
            offset = round(fraction * (len(self.points) - 1))
            self.frame_selected.emit(self.start_index + offset)
            event.accept()
        else:
            super().mousePressEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        theme = self.theme
        bounds = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        painter.setPen(QPen(QColor(theme.border), 1))
        painter.setBrush(QColor(theme.inset))
        painter.drawRoundedRect(bounds, 5, 5)
        painter.setBrush(Qt.NoBrush)
        if self.width() < 120 or self.height() < 80:
            return

        _, places, _, minimum_span = METRICS[self.target]
        font = painter.font()
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor(theme.muted))
        readings = [reading for _, reading, _, _ in self.points if reading is not None]
        if not readings:
            painter.drawText(bounds, Qt.AlignCenter, "Нет прогноза")
        if not self.points:
            return

        plot = self.plot_rect()
        last_offset = len(self.points) - 1
        spacing = plot.width() / last_offset if last_offset else 0
        origin_x = plot.left() if last_offset else plot.center().x()
        selected_offset = self.selected - self.start_index if self.selected is not None else -1
        if readings:
            low, high = min(readings), max(readings)
            spread = max(minimum_span, (high - low) * 1.22)
            low = (low + high - spread) / 2
            for fraction in (0.0, 0.5, 1.0):
                y = plot.bottom() - fraction * plot.height()
                painter.setPen(QPen(QColor(theme.border), 1))
                painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
                painter.setPen(QColor(theme.muted))
                painter.drawText(QRectF(3, y - 8, 49, 16), Qt.AlignRight | Qt.AlignVCenter,
                                 number(low + fraction * spread, places))

        path = QPainterPath()
        selected_point = None
        previous_generation = None
        for offset, (_, reading, generation, marked) in enumerate(self.points):
            x = origin_x + offset * spacing
            if marked:
                painter.setPen(QPen(QColor(theme.amber), 2))
                painter.drawLine(QPointF(x, plot.bottom() - 6), QPointF(x, plot.bottom()))
            if offset == selected_offset:
                painter.setPen(QPen(QColor(theme.blue), 1, Qt.DashLine))
                painter.drawLine(QPointF(x, plot.top()), QPointF(x, plot.bottom()))
            if reading is None:
                previous_generation = None
                continue
            point = QPointF(x, plot.bottom() - (reading - low) * plot.height() / spread)
            if generation != previous_generation:
                path.moveTo(point)
            else:
                path.lineTo(point)
            previous_generation = generation
            if offset == selected_offset:
                selected_point = point

        painter.setPen(QPen(QColor(theme.blue), 2))
        painter.drawPath(path)
        if selected_point is not None:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(theme.blue))
            painter.drawEllipse(selected_point, 3.5, 3.5)

        tick_count = min(len(self.points), max(2, int(plot.width()) // 88))
        ticks = [0] if tick_count == 1 else [round(i * last_offset / (tick_count - 1)) for i in range(tick_count)]
        for offset in ticks:
            x = origin_x + offset * spacing
            painter.setPen(QColor(theme.blue if offset == selected_offset else theme.muted))
            step = self.points[offset][0]
            painter.drawText(QRectF(x - 26, plot.bottom() + 2, 52, 17),
                             Qt.AlignHCenter | Qt.AlignVCenter, str(step))
        painter.end()


class QualityStrip(QFrame):
    def __init__(self):
        super().__init__()
        self.setProperty("role", "inset")
        layout = vertical(self, (10, 6, 10, 6), 3)
        header = horizontal()
        header.addWidget(label("Качество", "parameter"))
        header.addStretch()
        self.source_label = label("", "small")
        header.addWidget(self.source_label)
        layout.addLayout(header)

        metrics = horizontal(spacing=10)
        self.mae = label()
        self.mae.setToolTip("Средняя абсолютная ошибка прогноза DNBR.")
        self.accuracy = label()
        self.accuracy.setToolTip("Доля кадров, на которых режим определён верно.")
        self.count = label()
        metrics.addWidget(self.mae)
        metrics.addStretch()
        metrics.addWidget(self.accuracy)
        metrics.addStretch()
        metrics.addWidget(self.count)
        layout.addLayout(metrics)
        self.set_source("history")

    def set_source(self, source):
        self.source = source
        self.updated_at = None
        self.show_metrics({})

    def show_metrics(self, metrics):
        if metrics is None:
            source = "Симулятор  ·  обновление недоступно"
            if self.updated_at:
                source += "  ·  " + self.updated_at
            self.source_label.setText(source)
            set_tone(self.source_label, "warning")
            return

        self.updated_at = metrics.get("updated_at")
        source = "Контрольная выборка" if self.source == "history" else "Симулятор"
        if self.source == "live" and self.updated_at:
            source += "  ·  " + self.updated_at
        self.source_label.setText(source)
        set_tone(self.source_label, "unknown")

        accuracy = metrics.get("regime_accuracy")
        self.mae.setText("MAE DNBR  " + number(metrics.get("dnbr_mae"), 5))
        self.accuracy.setText("Верных режимов  " + number(100 * accuracy if accuracy is not None else None, 1, "%"))
        name = "Кадров" if self.source == "history" else "Прогнозов принято"
        self.count.setText(name + "  " + number(metrics.get("count"), 0))


class QualityStrip(QFrame):
    def __init__(self):
        super().__init__()
        self.setProperty("role", "inset")
        layout = vertical(self, (10, 6, 10, 6), 3)
        header = horizontal()
        header.addWidget(label("Качество", "parameter"))
        header.addStretch()
        self.source_label = label("", "small")
        header.addWidget(self.source_label)
        layout.addLayout(header)

        metrics = horizontal(spacing=10)
        self.mae = label()
        self.mae.setToolTip("Средняя абсолютная ошибка прогноза DNBR.")
        self.accuracy = label()
        self.accuracy.setToolTip("Доля кадров, на которых режим определён верно.")
        self.count = label()
        metrics.addWidget(self.mae)
        metrics.addStretch()
        metrics.addWidget(self.accuracy)
        metrics.addStretch()
        metrics.addWidget(self.count)
        layout.addLayout(metrics)
        self.set_source("history")

    def set_source(self, source):
        self.source = source
        self.updated_at = None
        self.show_metrics({})

    def show_metrics(self, metrics):
        if metrics is None:
            source = "Симулятор  ·  обновление недоступно"
            if self.updated_at:
                source += "  ·  " + self.updated_at
            self.source_label.setText(source)
            set_tone(self.source_label, "warning")
            return

        self.updated_at = metrics.get("updated_at")
        source = "Контрольная выборка" if self.source == "history" else "Симулятор"
        if self.source == "live" and self.updated_at:
            source += "  ·  " + self.updated_at
        self.source_label.setText(source)
        set_tone(self.source_label, "unknown")

        accuracy = metrics.get("regime_accuracy")
        self.mae.setText("MAE DNBR  " + number(metrics.get("dnbr_mae"), 5))
        self.accuracy.setText("Верных режимов  " + number(100 * accuracy if accuracy is not None else None, 1, "%"))
        name = "Кадров" if self.source == "history" else "Прогнозов принято"
        self.count.setText(name + "  " + number(metrics.get("count"), 0))


class ForecastPane(QFrame):
    frame_selected = pyqtSignal(int)
    page_requested = pyqtSignal(int)
    follow_requested = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setProperty("role", "panel")
        layout = vertical(self, (14, 12, 14, 12), 8)
        header = horizontal()
        header.addWidget(label("Прогноз на 10 минут", "section"))
        header.addStretch()
        self.model = label("—", "pill")
        header.addWidget(self.model)
        layout.addLayout(header)
        self.classifier = label("", "small")
        self.classifier.hide()
        layout.addWidget(self.classifier)
        metric_row = horizontal(spacing=8)
        self.metric_group = QButtonGroup(self)
        self.target = next(iter(METRICS))
        self.plot_frames = ()
        self.plot_index = None
        self.plot_start = 0
        self.plot_events = {}
        self.metrics = {}
        for target in METRICS:
            metric = ForecastMetric(target)
            self.metrics[target] = metric
            self.metric_group.addButton(metric)
            metric_row.addWidget(metric, 1)
            metric.chosen.connect(self.select_target)
        self.metrics[self.target].setChecked(True)
        layout.addLayout(metric_row)
        self.plot = ForecastPlot()
        self.plot.frame_selected.connect(self.frame_selected.emit)
        layout.addWidget(self.plot, 1)

        timeline = horizontal(spacing=5)
        self.older = tool_button("‹")
        self.older.setToolTip("Назад на полграфика")
        self.older.setAccessibleName("Назад по истории прогноза")
        self.older.clicked.connect(lambda: self.page_requested.emit(-1))
        timeline.addWidget(self.older)
        self.slider = TimelineSlider(Qt.Horizontal)
        self.slider.setAccessibleName("Шаг на шкале истории")
        self.slider.setToolTip("Нажмите на шкалу или потяните ползунок.")
        self.slider.valueChanged.connect(self.frame_selected.emit)
        timeline.addWidget(self.slider, 1)
        self.newer = tool_button("›")
        self.newer.setToolTip("Вперёд на полграфика")
        self.newer.setAccessibleName("Вперёд по истории прогноза")
        self.newer.clicked.connect(lambda: self.page_requested.emit(1))
        timeline.addWidget(self.newer)
        self.follow = tool_button("К текущему")
        self.follow.clicked.connect(lambda: self.follow_requested.emit())
        self.follow.hide()
        timeline.addWidget(self.follow)
        self.events = SelectBox()
        self.events.setAccessibleName("События на шкале")
        self.events.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.events.setMinimumContentsLength(13)
        self.events.setMaximumWidth(190)
        self.events.activated[int].connect(self.select_event)
        self.clear_events()
        timeline.addWidget(self.events)
        layout.addLayout(timeline)
        explanation_row = horizontal()
        self.explanation_source = label("", "small")
        self.explanation_source.hide()
        explanation_row.addWidget(self.explanation_source)
        explanation_row.addStretch()
        self.details_button = tool_button("Подробнее")
        self.details_button.hide()
        explanation_row.addWidget(self.details_button)
        layout.addLayout(explanation_row)
        self.explanation = label("—", "secondary", wrap=True)
        self.explanation.setMinimumHeight(36)
        self.explanation.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        layout.addWidget(self.explanation)
        self.quality = QualityStrip()
        layout.addWidget(self.quality)

    def clear_events(self):
        self.events.clear()
        self.events.addItem("События", None)
        self.events.setEnabled(False)

    def add_event(self, index, title, details):
        self.events.addItem(title, index)
        self.events.setItemData(self.events.count() - 1, details, Qt.ToolTipRole)
        self.events.setEnabled(True)

    def select_event(self, item_index):
        index = self.events.itemData(item_index)
        if index is not None:
            self.frame_selected.emit(index)

    def show_timeline(self, frames, index, start, count, events, reviewing_live=False):
        self.plot_frames = frames
        self.plot_index = index
        self.plot_start = start
        self.plot_events = events
        self.draw_plot()
        with QSignalBlocker(self.slider):
            self.slider.setRange(0, max(0, count - 1))
            self.slider.setValue(index if index is not None else 0)
        self.slider.setEnabled(count > 1)
        self.older.setEnabled(index is not None and index > 0)
        self.newer.setEnabled(index is not None and index < count - 1)
        self.follow.setVisible(reviewing_live)
        if self.events.currentData() != index:
            self.events.setCurrentIndex(self.events.findData(index) if index in events else 0)
        self.events.setToolTip(events.get(index, "Перейти к смене режима или событию датчика."))

    def draw_plot(self):
        self.plot.set_data(self.plot_frames, self.target, self.plot_index, self.plot_start, self.plot_events)

    def select_target(self, target):
        self.target = target
        self.draw_plot()

    def render(self, snapshot, explanation, ornith=False):
        self.model.setText(model_name(snapshot.active_model_id))
        self.model.setToolTip(snapshot.active_model_id or "")
        self.classifier.setToolTip(mode_name(snapshot.classifier_regime))
        self.classifier.setVisible(bool(snapshot.classifier_regime and snapshot.classifier_regime != snapshot.regime))
        self.classifier.setText("Классификатор  ·  " + mode_name(snapshot.classifier_regime))
        forecast = snapshot.forecast or {}
        for target, metric in self.metrics.items():
            metric.set_value(forecast.get(target))
        self.set_explanation(explanation, ornith)

    def set_explanation(self, text, ornith=False):
        self.explanation.setText(text or "—")
        self.explanation_source.setText("Пояснение Ornith" if ornith else "Локальное пояснение")
        self.explanation_source.setVisible(bool(text))

    def clear(self):
        self.model.setText("—")
        self.classifier.hide()
        for metric in self.metrics.values():
            metric.set_value(None)
        self.show_timeline((), None, 0, 0, {})
        self.details_button.hide()
        self.set_explanation(None)


def table_widget():
    table = QTableWidget()
    table.verticalHeader().hide()
    table.verticalHeader().setDefaultSectionSize(28)
    table.horizontalHeader().setMinimumSectionSize(54)
    table.horizontalHeader().setHighlightSections(False)
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
    return table


def item(value, right=False, tooltip=None, color=None):
    entry = QTableWidgetItem(value)
    if right:
        entry.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
    if tooltip:
        entry.setToolTip(tooltip)
    if color:
        entry.setForeground(QColor(color))
    return entry


class FocusPane(QFrame):
    def __init__(self):
        super().__init__()
        self.setProperty("role", "panel")
        self.view = None
        layout = vertical(self, (14, 12, 14, 12), 9)
        header = horizontal()
        header.addWidget(label("Детали контура", "section"))
        header.addStretch()
        self.scope = SelectBox()
        self.scope.setAccessibleName("Контур для детализации")
        for key, title in FOCUS_CASES.items():
            self.scope.addItem(title, key)
        header.addWidget(self.scope)
        layout.addLayout(header)
        self.title = label("—", "mode")
        layout.addWidget(self.title)
        self.table = table_widget()
        self.table.setMinimumHeight(164)
        layout.addWidget(self.table, 1)
        self.note = label("", "secondary", wrap=True)
        self.note.hide()
        layout.addWidget(self.note)
        self.scope.currentIndexChanged.connect(self.render)

    def set_view(self, view):
        self.view = view
        self.render()

    def render(self):
        if self.view is None or self.view.snapshot.error:
            self.title.setText("—")
            self.note.hide()
            self.render_rows(("Параметр", "Значение"), ())
            return
        snap, raw = self.view.snapshot, self.view.frame.raw
        scope = self.scope.currentData()
        if scope == "auto":
            if any(state["fault"] for state in snap.sensors.values()):
                scope = "sensors"
            else:
                scope = FOCUS_BY_REGIME.get(snap.regime, "primary")
        self.title.setText(FOCUS_CASES[scope])
        if scope == "sensors":
            rows, notes = [], []
            labels = {"pressure_primary": ("Давление", 3, "МПа"), "pg_level": ("Уровень ПГ", 1, "мм")}
            for channel, state in snap.sensors.items():
                desc, digits, unit = labels[channel]
                rows.append((desc, number(state["raw"], digits, unit), number(state["restored"], digits, unit)))
                if state["fault"]:
                    notes.append(f"{desc}  ·  {SENSOR_FAULT_LABELS.get(state['fault'], 'Недостоверное показание')}")
            recorded = self.view.frame.reported_virtual_sensor
            if isinstance(recorded, dict) and isinstance(recorded.get("enabled"), bool):
                notes.append("Замещение на сервере: " + ("включено" if recorded["enabled"] else "выключено"))
            self.note.setText("\n".join(notes))
            self.note.setVisible(bool(notes))
            self.render_rows(("Канал", "Физический", "Виртуальный"), rows)
            return
        self.note.hide()
        if scope == "primary":
            rows = [(f"Петля {i}", number(raw.get(f"loop{i}_temp_in_c"), 1, "°C"),
                     number(raw.get(f"loop{i}_temp_out_c"), 1, "°C")) for i in range(1, 5)]
            rows.extend((("Вибрация ГЦН", "", number(raw.get("mcp_vibration_mm_s"), 2, "мм/с")),
                         ("Обороты ГЦН", "", number(raw.get("mcp_speed_rpm"), 0, "об/мин"))))
            self.render_rows(("Параметр", "Вход", "Выход"), rows)
            return
        if scope == "secondary":
            sg = snap.sensors["pg_level"]
            measurements = (
                ("Питательная вода", raw.get("feedwater_flow_tph"), 1, "т/ч"),
                ("Пар", raw.get("steam_flow_tph"), 1, "т/ч"),
                ("Невязка расходов", snap.assessment.get("feedwater_minus_steam_tph"), 1, "т/ч"),
                ("Уровень парогенератора", sg.get("restored") if sg["fault"] else sg["raw"], 1, "мм"),
            )
        elif scope == "grid":
            measurements = (
                ("Электрическая мощность", raw.get("electric_power_mw"), 1, "МВт"),
                ("Задание сети", raw.get("grid_target_mw"), 1, "МВт"),
                ("Отклонение от задания", snap.features.get("grid_load_delta_mw"), 1, "МВт"),
                ("Тепловая мощность", raw.get("core_thermal_mw"), 1, "МВт"),
                ("Ксеноновый индекс", raw.get("xenon_osc_index"), 2, ""),
            )
        else:
            measurements = (
                ("Температура воздуха", raw.get("ambient_temp_c"), 1, "°C"),
                ("Влажность", raw.get("humidity_pct"), 0, "%"),
                ("Скорость ветра", raw.get("wind_speed_ms"), 1, "м/с"),
                ("Охлаждающая вода", raw.get("cooling_water_temp_c"), 1, "°C"),
                ("Индекс метеонагрузки", snap.features.get("weather_load_index"), 2, ""),
                ("Вакуум конденсатора", raw.get("condenser_vacuum_kpa"), 2, "кПа"),
            )
        self.render_rows(("Параметр", "Значение"),
                         [(key, number(value, digits, unit)) for key, value, digits, unit in measurements])

    def render_rows(self, headers, rows):
        self.table.setUpdatesEnabled(False)
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        columns = self.table.horizontalHeader()
        columns.setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, len(headers)):
            columns.setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.table.setRowCount(len(rows))
        for row_no, values in enumerate(rows):
            for col, value in enumerate(values):
                self.table.setItem(row_no, col, item(value, right=col > 0))
        self.table.setUpdatesEnabled(True)
