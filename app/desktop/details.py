from PyQt5.QtWidgets import QDialog, QDialogButtonBox, QFrame, QScrollArea, QWidget

from .widgets import label, mode_name, vertical


class ExplanationDialog(QDialog):
    def __init__(self, generation, regime, explanation, with_ornith, parent=None):
        super().__init__(parent)
        self.generation = generation
        self.explanation = explanation
        self.setWindowTitle("Подробнее о прогнозе")
        self.resize(650, 480)
        self.setMinimumSize(460, 370)

        layout = vertical(self, (14, 13, 14, 12), 9)
        layout.addWidget(label(f"Шаг {explanation.step}  ·  {mode_name(regime)}", "section"))
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("scrollBody")
        self.content = vertical(content, (0, 3, 9, 3), 7)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        data = explanation.details
        self.add_section("Что произошло", (explanation.observed, *data["signals"]))
        self.add_section("Почему эта модель", (explanation.model_reason, data["validation"]))
        self.add_section("Прогноз на 10 минут", (*data["forecast"], explanation.forecast_note))

        self.commentary = None
        if with_ornith:
            self.commentary = self.add_section("Комментарий Ornith", ("Запрашиваем пояснение…",))
        self.content.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText("Закрыть")
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)

    def add_section(self, title, lines):
        card = QFrame()
        card.setProperty("role", "inset")
        items = vertical(card, (9, 7, 9, 7), 4)
        items.addWidget(label(title, "parameter"))
        body = label("\n".join(line for line in lines if line), wrap=True)
        items.addWidget(body)
        self.content.addWidget(card)
        return body

    def set_ornith_result(self, event):
        if self.commentary is None:
            return
        if event["event"] == "ornith_explanation":
            self.commentary.setText(event["text"])
        else:
            self.commentary.setText("Ornith не вернул проверенное пояснение. Данные этого шага показаны выше.")
