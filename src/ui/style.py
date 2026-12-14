"""Thème visuel SnapBox (clair, sobre, orienté atelier)."""
from __future__ import annotations

from PySide6.QtGui import QColor, QFont, QPalette

ACCENT = "#1a56db"

QSS = """
QMainWindow, QDialog { background: #f3f5f8; }
QToolBar { background: #ffffff; border: none; border-bottom: 1px solid #d9dee6; spacing: 1px; padding: 2px 3px; }
QToolBar:left, QToolBar:right { border-bottom: none; border-right: 1px solid #d9dee6; }
QToolBar::separator:horizontal { background: #d9dee6; width: 1px; margin: 5px 3px; }
QToolBar::separator:vertical { background: #d9dee6; height: 1px; margin: 3px 5px; }
QToolBar QToolButton { color: #1f2937; padding: 3px; border: 1px solid transparent; border-radius: 5px; font-size: 11px; }
QToolBar QToolButton:hover { background: #eaf1fd; border-color: #c3d7f7; }
QToolBar QToolButton:checked { background: #d2e3fc; border-color: #8fb0ef; color: #0b3d91; }
QToolBar QToolButton:pressed { background: #c3d7f7; }
QToolBar QToolButton:disabled { color: #a0aec0; }
QToolBar QToolButton#qt_toolbar_ext_button { background: #eef1f6; border: 1px solid #c8cfda; }
QDockWidget { font-weight: 600; color: #334155; }
QDockWidget::title { background: #eef1f6; padding: 5px 8px; border-bottom: 1px solid #d9dee6; }
QTreeWidget, QListWidget, QTableWidget { background: #ffffff; border: 1px solid #d9dee6; border-radius: 4px; }
QTreeWidget::item { padding: 2px 0; }
QTreeWidget::item:selected, QListWidget::item:selected { background: #d2e3fc; color: #0b2a5b; }
QGroupBox { border: 1px solid #d9dee6; border-radius: 6px; margin-top: 14px; background: #ffffff; padding: 6px; }
QGroupBox::title { subcontrol-origin: margin; left: 8px; padding: 0 4px; color: #1f3b70; font-weight: 600; }
QLineEdit { background: #ffffff; border: 1px solid #c8cfda; border-radius: 4px; padding: 2px 4px; min-height: 20px; }
QLineEdit:focus { border-color: #1a56db; }
/* bordure et flèches natives : une bordure QSS supprimerait le dessin des flèches */
QDoubleSpinBox, QSpinBox, QComboBox { min-height: 22px; }
QDoubleSpinBox QLineEdit, QSpinBox QLineEdit { border: none; background: transparent; padding: 0; min-height: 0; }
QPushButton { background: #ffffff; border: 1px solid #c8cfda; border-radius: 4px; padding: 4px 10px; }
QPushButton:hover { background: #eef4ff; border-color: #8fb0ef; }
QPushButton:pressed { background: #dbe7fd; }
QPushButton#primary { background: #1a56db; color: white; border-color: #1a56db; font-weight: 600; }
QPushButton#primary:hover { background: #1749b8; }
QPushButton#danger { color: #b42318; }
QStatusBar { background: #ffffff; border-top: 1px solid #d9dee6; color: #475569; }
QFrame#viewBar { background: #ffffff; border-top: 1px solid #d9dee6; }
QStatusBar[alert="true"] { background: #fdecea; border-top: 1px solid #f3b4ae; color: #9b1c13; font-weight: 600; }
QFrame#hud { background: rgba(255,255,255,235); border: 1px solid #9db7ea; border-radius: 8px; }
QLabel#hudTitle { color: #1f3b70; font-weight: 700; padding: 0 4px; }
QFrame#hud QToolButton { border: 1px solid transparent; border-radius: 4px; padding: 3px 5px; color: #1f2937; }
QFrame#hud QToolButton:hover { background: #e8f0fe; }
QFrame#hud QToolButton:checked { background: #d2e3fc; border-color: #8fb0ef; }
QFrame#hud QToolButton#exitTool { background: #fff4e5; border: 1px solid #f0b866; color: #8a4b00; font-weight: 600; }
QFrame#hud QToolButton#exitTool:hover { background: #ffe6c2; }
QToolBar QToolButton#exitTool:enabled { background: #fff4e5; color: #8a4b00; font-weight: 600; }
QToolBar QToolButton#exitTool:enabled:hover { background: #ffe6c2; }
QToolButton#choice { background: #ffffff; border: 1px solid #d9dee6; border-radius: 4px; padding: 4px 3px; color: #1f2937; }
QToolButton#choice:hover { background: #eef4ff; border-color: #8fb0ef; }
QToolButton#choice:checked { background: #d2e3fc; border-color: #1a56db; color: #0b3d91; }
QToolButton#anchor { background: #ffffff; border: 1px solid #c8cfda; border-radius: 3px; }
QToolButton#anchor:hover { background: #e8f0fe; }
QToolButton#anchor:checked { background: #1a56db; border-color: #1a56db; }
QFrame#miniFace { background: #eef3fa; border: 1px solid #9db7ea; border-radius: 3px; }
QToolButton#edge { background: #ffffff; border: 1px solid #c8cfda; border-radius: 4px; padding: 3px 7px; color: #475569; }
QToolButton#edge:hover { background: #fff1dc; border-color: #f0a848; }
QToolButton#edge:checked { background: #1a56db; border-color: #1a56db; color: #ffffff; font-weight: 600; }
QFrame#panelFooter { background: #ffffff; border-top: 1px solid #d9dee6; }
QPushButton:disabled { color: #a0aec0; background: #f4f6f9; border-color: #dfe4ec; }
QPushButton#primary:disabled { background: #b9cbf2; border-color: #b9cbf2; color: #ffffff; }
QLabel#badge { background: #fff4e5; color: #8a4b00; border: 1px solid #ffd59e; border-radius: 4px; padding: 1px 6px; }
QLabel#badgeOk { background: #e8f7ee; color: #1b6b3a; border: 1px solid #b6e3c6; border-radius: 4px; padding: 1px 6px; }
QLabel#hint { color: #64748b; }
QLabel#title { font-size: 14px; font-weight: 700; color: #1f2937; }
QTabWidget::pane { border: 1px solid #d9dee6; background: #ffffff; border-radius: 4px; }
QTabBar::tab { padding: 6px 12px; }
#compactTabs QTabBar::tab { padding: 6px 8px; }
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
