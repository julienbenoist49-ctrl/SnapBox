"""Champ numérique acceptant indifféremment « 15.5 » et « 15,5 » (le pavé numérique français tape un point)."""
from __future__ import annotations

from PySide6.QtCore import QEvent
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QDoubleSpinBox


class NumberSpin(QDoubleSpinBox):
    def keyPressEvent(self, ev) -> None:
        point = self.locale().decimalPoint()
        if ev.text() in (".", ",") and ev.text() != point:
            ev = QKeyEvent(QEvent.KeyPress, ev.key(), ev.modifiers(), point)
        super().keyPressEvent(ev)
