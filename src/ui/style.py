"""Thème visuel SnapBox (clair, sobre, orienté atelier)."""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette

ACCENT = "#1a56db"

QSS = """
QMainWindow, QDialog { background: #f3f5f8; }
QToolBar#ribbon { background: #ffffff; border-bottom: 1px solid #d9dee6; spacing: 2px; padding: 3px 6px; }
QToolBar#ribbon QToolButton { color: #1f2937; padding: 3px 5px; border-radius: 5px; font-size: 11px; min-width: 46px; }
QToolBar#ribbon QToolButton:hover { background: #e8f0fe; }
QToolBar#ribbon QToolButton:checked { background: #d2e3fc; color: #0b3d91; }
QToolBar#ribbon QToolButton:pressed { background: #c3d7f7; }
QToolBar#ribbon QToolButton::menu-indicator { subcontrol-position: bottom right; width: 7px; }
QToolBar#ribbon QToolButton[popupMode="1"] { padding-right: 16px; }
QToolBar#ribbon QToolButton[popupMode="2"] { padding-right: 10px; }
QLabel#ribbonGroup { color: #8a94a6; font-size: 9px; padding: 0 2px; }
QDockWidget { font-weight: 600; color: #334155; }
QDockWidget::title { background: #eef1f6; padding: 5px 8px; border-bottom: 1px solid #d9dee6; }
QTreeWidget, QListWidget, QTableWidget { background: #ffffff; border: 1px solid #d9dee6; border-radius: 4px; }
QTreeWidget::item { padding: 2px 0; }
QTreeWidget::item:selected, QListWidget::item:selected { background: #d2e3fc; color: #0b2a5b; }
QGroupBox { border: 1px solid #d9dee6; border-radius: 6px; margin-top: 14px; background: #ffffff; padding: 6px; }
QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px; color: #1f3b70; font-weight: 600; }
QLineEdit, QDoubleSpinBox, QSpinBox, QComboBox { background: #ffffff; border: 1px solid #c8cfda; border-radius: 4px; padding: 2px 4px; min-height: 20px; }
QLineEdit:focus, QDoubleSpinBox:focus, QSpinBox:focus, QComboBox:focus { border-color: #1a56db; }
QPushButton { background: #ffffff; border: 1px solid #c8cfda; border-radius: 4px; padding: 4px 10px; }
QPushButton:hover { background: #eef4ff; border-color: #8fb0ef; }
QPushButton:pressed { background: #dbe7fd; }
QPushButton#primary { background: #1a56db; color: white; border-color: #1a56db; font-weight: 600; }
QPushButton#primary:hover { background: #1749b8; }
QPushButton#danger { color: #b42318; }
QStatusBar { background: #ffffff; border-top: 1px solid #d9dee6; color: #475569; }
QFrame#viewBar { background: #ffffff; border-top: 1px solid #d9dee6; }
QFrame#hud { background: rgba(255,255,255,235); border: 1px solid #9db7ea; border-radius: 8px; }
QLabel#badge { background: #fff4e5; color: #8a4b00; border: 1px solid #ffd59e; border-radius: 4px; padding: 1px 6px; }
QLabel#badgeOk { background: #e8f7ee; color: #1b6b3a; border: 1px solid #b6e3c6; border-radius: 4px; padding: 1px 6px; }
QLabel#hint { color: #64748b; }
QLabel#title { font-size: 14px; font-weight: 700; color: #1f2937; }
QTabWidget::pane { border: 1px solid #d9dee6; background: #ffffff; border-radius: 4px; }
QTabBar::tab { padding: 6px 12px; }
QTabBar::tab:selected { color: #1a56db; font-weight: 600; }
QScrollArea { border: none; }
"""


def apply_style(app) -> None:
    app.setStyle("Fusion")
    pal = QPalette()
    pal.setColor(QPalette.Window, QColor("#f3f5f8"))
    pal.setColor(QPalette.Base, QColor("#ffffff"))
    pal.setColor(QPalette.AlternateBase, QColor("#f7f9fc"))
    pal.setColor(QPalette.Highlight, QColor("#2f6fe4"))
    pal.setColor(QPalette.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.Text, QColor("#1f2937"))
    pal.setColor(QPalette.WindowText, QColor("#1f2937"))
    pal.setColor(QPalette.Button, QColor("#ffffff"))
    pal.setColor(QPalette.ButtonText, QColor("#1f2937"))
    pal.setColor(QPalette.ToolTipBase, QColor("#1f2937"))
    pal.setColor(QPalette.ToolTipText, QColor("#ffffff"))
    app.setPalette(pal)
    font = QFont("Segoe UI", 9)
    app.setFont(font)
    app.setStyleSheet(QSS)
