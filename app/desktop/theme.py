from dataclasses import dataclass

from PyQt5.QtGui import QColor, QPalette


@dataclass(frozen=True)
class Theme:
    background: str
    panel: str
    inset: str
    raised: str
    border: str
    text: str
    muted: str
    blue: str
    active: str
    active_text: str
    green: str
    amber: str
    red: str
    selection: str


DARK = Theme(
    background="#10151c",
    panel="#19212b",
    inset="#141b24",
    raised="#222d3a",
    border="#303d4c",
    text="#eef3f8",
    muted="#a4b4c6",
    blue="#79b9fb",
    active="#2f78c4",
    active_text="#ffffff",
    green="#65d5ad",
    amber="#ffcf7e",
    red="#ffa0a1",
    selection="#28445f",
)
LIGHT = Theme(
    background="#eaf0f6",
    panel="#ffffff",
    inset="#f5f8fc",
    raised="#e8f0f8",
    border="#cbd7e3",
    text="#172b40",
    muted="#4d6278",
    blue="#2168ab",
    active="#2168ab",
    active_text="#ffffff",
    green="#087752",
    amber="#805204",
    red="#aa2537",
    selection="#deebf9",
)


def refresh(widget):
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)
    widget.update()


def stylesheet(t):
    return f"""
    QMainWindow, QDialog {{ background: {t.background}; }}
    QWidget {{ color: {t.text}; font-family: "Segoe UI"; font-size: 13px; }}
    QWidget#dashboard, QWidget#scrollBody, QScrollArea, QScrollArea > QWidget > QWidget {{
        background: {t.background};
    }}
    QScrollArea, QStatusBar {{ border: none; }}
    QStatusBar {{ background: {t.background}; color: {t.muted}; }}
    QLabel {{ background: transparent; }}
    QLabel[role="title"] {{ font-size: 28px; font-weight: 650; }}
    QLabel[role="section"] {{ font-size: 17px; font-weight: 650; }}
    QLabel[role="small"] {{ color: {t.muted}; font-size: 12px; }}
    QLabel[role="secondary"] {{ color: {t.muted}; }}
    QLabel[role="mode"] {{ font-size: 16px; font-weight: 650; }}
    QLabel[role="metric"] {{ font-size: 24px; font-weight: 650; }}
    QLabel[role="indicator"] {{ font-size: 16px; font-weight: 650; }}
    QLabel[role="parameter"] {{ font-size: 13px; font-weight: 600; }}
    QLabel[role="pill"] {{
        color: {t.muted}; font-size: 12px; font-weight: 600;
        background: {t.inset}; border: 1px solid {t.border}; border-radius: 6px; padding: 5px 9px;
    }}
    QLabel[tone="normal"], QLabel[tone="ready"] {{ color: {t.green}; }}
    QLabel[tone="warning"], QLabel[tone="busy"] {{ color: {t.amber}; }}
    QLabel[tone="critical"], QLabel[tone="error"] {{ color: {t.red}; }}
    QLabel[tone="unknown"] {{ color: {t.muted}; }}
    QFrame[role="panel"] {{ background: {t.panel}; border: 1px solid {t.border}; border-radius: 9px; }}
    QFrame[role="inset"] {{ background: {t.inset}; border: 1px solid {t.border}; border-radius: 6px; }}
    QPushButton, QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit {{
        background: {t.inset}; border: 1px solid {t.border}; border-radius: 5px;
        min-height: 30px; padding: 0 10px; selection-background-color: {t.selection};
    }}
    QPushButton:hover, QComboBox:hover, QSpinBox:hover, QDoubleSpinBox:hover, QLineEdit:hover {{
        background: {t.raised};
    }}
    QPushButton[variant="metric"] {{ min-height: 67px; max-height: 67px; padding: 0; }}
    QPushButton[variant="metric"]:checked {{ border-color: {t.blue}; background: {t.selection}; }}
    QPushButton:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QLineEdit:focus {{
        border-color: {t.blue};
    }}
    QPushButton[variant="primary"] {{
        background: {t.active}; color: {t.active_text}; border-color: {t.active}; font-weight: 650;
    }}
    QPushButton[variant="primary"]:hover {{ border-color: {t.text}; }}
    QPushButton[variant="danger"] {{ color: {t.red}; border-color: {t.red}; font-weight: 650; }}
    QPushButton:disabled, QPushButton[variant="danger"]:disabled, QComboBox:disabled, QSpinBox:disabled,
    QDoubleSpinBox:disabled, QCheckBox:disabled, QLabel:disabled {{ color: {t.muted}; }}
    QPushButton:disabled, QPushButton[variant="danger"]:disabled {{ background: {t.inset}; border-color: {t.border}; }}
    QComboBox {{ padding-right: 26px; }}
    QComboBox::drop-down {{ width: 23px; border: none; }}
    QComboBox::down-arrow {{ image: none; }}
    QComboBox QAbstractItemView {{
        color: {t.text}; background: {t.panel}; border: 1px solid {t.border};
        selection-background-color: {t.selection}; selection-color: {t.text}; outline: none;
    }}
    QAbstractSpinBox {{ padding-right: 4px; }}
    QCheckBox {{ spacing: 7px; }}
    QToolTip {{ color: {t.text}; background: {t.raised}; border: 1px solid {t.border}; }}
    QTableWidget {{
        gridline-color: {t.border}; border: none; border-radius: 5px; background: {t.inset};
        alternate-background-color: {t.panel}; selection-background-color: {t.selection};
        selection-color: {t.text}; outline: none;
    }}
    QTableWidget::item {{ padding: 3px 6px; }}
    QHeaderView {{ background: {t.inset}; }}
    QHeaderView::section {{
        color: {t.muted}; background: {t.inset}; border: none; border-bottom: 1px solid {t.border};
        padding: 5px 6px; font-size: 11px; font-weight: 600;
    }}
    QScrollBar:vertical {{ background: {t.background}; width: 9px; margin: 2px 0; }}
    QScrollBar:horizontal {{ background: {t.background}; height: 9px; margin: 0 2px; }}
    QScrollBar::handle {{ background: {t.border}; border-radius: 4px; min-height: 20px; min-width: 20px; }}
    QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
    QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
    """


def apply_theme(app, theme):
    palette = QPalette()
    for role, value in (
        (QPalette.Window, theme.background), (QPalette.WindowText, theme.text),
        (QPalette.Base, theme.inset), (QPalette.AlternateBase, theme.panel),
        (QPalette.Text, theme.text), (QPalette.Button, theme.raised),
        (QPalette.ButtonText, theme.text), (QPalette.Highlight, theme.selection),
        (QPalette.HighlightedText, theme.text), (QPalette.ToolTipBase, theme.raised),
        (QPalette.ToolTipText, theme.text),
    ):
        palette.setColor(role, QColor(value))
    app.setPalette(palette)
    app.setStyleSheet(stylesheet(theme))
