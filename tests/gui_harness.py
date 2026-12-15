"""Socle des scénarios d'interface exécutés dans un sous-processus (voir ``test_ui_stability.py``).

Pilote la vraie fenêtre principale par de vrais événements Qt. Toute erreur imprévue du produit passe par
``crash.log`` : un scénario est réussi s'il se termine sans en avoir écrit (hors erreurs provoquées exprès).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.pop("QT_QPA_PLATFORM", None)
if os.environ.get("SNAPBOX_GL") == "software":  # avant tout import de VTK ou de Qt OpenGL
    from src.render import gl_support

    gl_support.apply_mode("software")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QKeyEvent, QMouseEvent, QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from src.core import commands as C  # noqa: E402
from src.core import crashlog  # noqa: E402
from src.core import transform as tf  # noqa: E402
from src.core.library import Library  # noqa: E402
from src.core.paths import get_crash_log_path  # noqa: E402
from src.core.samples import ensure_samples  # noqa: E402
from src.core.settings import Settings  # noqa: E402
from src.render.camera import world_to_display  # noqa: E402
from src.ui.controller import Controller  # noqa: E402
from src.ui.main_window import MainWindow  # noqa: E402
from src.ui.style import apply_style  # noqa: E402

KINDS = {"press": QEvent.MouseButtonPress, "release": QEvent.MouseButtonRelease, "move": QEvent.MouseMove, "dbl": QEvent.MouseButtonDblClick}


class Gui:
    def __init__(self, width: int = 1280, height: int = 800):
        self.app = QApplication.instance() or QApplication([])
        apply_style(self.app)
        self.boxes: list[tuple] = []
        for name in ("warning", "critical", "information"):
            setattr(QMessageBox, name, staticmethod(lambda *a, **k: self.boxes.append(a[1:3]) or QMessageBox.Ok))
        settings = Settings()
        lib = Library.from_settings(settings)
        ensure_samples(lib)
        lib.refresh()
        self.lib = lib
        self.ctl = Controller(settings, lib)
        self.alerts: list[str] = []
        self.ctl.alertRaised.connect(self.alerts.append)
        self.win = MainWindow(self.ctl)
        self.win.resize(width, height)
        self.win.show()
        self.v = self.win.viewport
        self.menus: list[QPoint] = []
        self.v.contextMenuRequested.disconnect()  # un menu contextuel réel bloquerait le scénario
        self.v.contextMenuRequested.connect(self.menus.append)
        self.pump()

    @property
    def doc(self):
        return self.ctl.document

    def pump(self, ms: int = 0) -> None:
        for _ in range(3):
            self.app.processEvents()
            self.v.flush_render() if hasattr(self, "v") else None  # l'image programmée est dessinée
        if ms:
            from PySide6.QtTest import QTest

            QTest.qWait(ms)

    # ---------------------------------------------------------------- pièces
    def plate(self, w=120, h=80, t=4, at=None) -> str:
        pid = self.ctl.insert_generated("plate", {"width": w, "height": h, "thickness": t})
        if at is not None:
            self.ctl.run(C.MoveBy([pid], tf.translation(*tf.sub(at, tf.get_translation(self.doc.assembly.world(pid))))))
        self.pump()
        return pid

    def bounds(self, nid: str):
        return self.doc.provider.node_world_bounds(self.doc.assembly, nid)

    def at(self, world) -> QPoint:
        """Point Qt du viewport où se projette un point de la scène."""
        d = world_to_display(self.v.renderer, world)
        return self.v._qt_point((d[0], d[1]))

    # ---------------------------------------------------------------- souris et clavier
    def mouse(self, kind: str, pos, button=Qt.LeftButton, held=None, mods=Qt.NoModifier) -> None:
        if held is None:
            held = button if kind in ("press", "dbl") else Qt.NoButton
        p = QPointF(pos)
        ev = QMouseEvent(KINDS[kind], p, self.v.vtk.mapToGlobal(p), Qt.NoButton if kind == "move" else button, held, mods)
        QApplication.sendEvent(self.v.vtk, ev)
        self.pump()

    def hover(self, pos) -> None:
        self.mouse("move", pos)
        for _ in range(100):  # le survol est différé ; Windows peut déclencher son minuteur bien après l'échéance
            if not self.v._hover_timer.isActive():
                break
            self.pump(10)

    def click(self, pos, button=Qt.LeftButton, mods=Qt.NoModifier) -> None:
        self.mouse("press", pos, button, mods=mods)
        self.mouse("release", pos, button, mods=mods)

    def drag(self, start: QPoint, end: QPoint, button=Qt.LeftButton, mods=Qt.NoModifier, steps: int = 6, release: bool = True) -> None:
        self.mouse("press", start, button, mods=mods)
        for i in range(1, steps + 1):
            self.mouse("move", start + (end - start) * i / steps, held=button, mods=mods)
        if release:
            self.mouse("release", end, button, mods=mods)

    def wheel(self, pos, delta: int = 120) -> None:
        p = QPointF(pos)
        QApplication.sendEvent(self.v.vtk, QWheelEvent(p, self.v.vtk.mapToGlobal(p), QPoint(), QPoint(0, delta), Qt.NoButton,
                                                       Qt.NoModifier, Qt.NoScrollPhase, False))
        self.pump()

    def key(self, key, text: str = "", mods=Qt.NoModifier) -> None:
        for t in (QEvent.KeyPress, QEvent.KeyRelease):
            QApplication.sendEvent(self.v.vtk, QKeyEvent(t, key, mods, text))
        self.pump()

    # ---------------------------------------------------------------- fin de scénario
    def crash_log(self) -> str:
        path = get_crash_log_path()
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def clear_crash_log(self) -> None:
        get_crash_log_path().unlink(missing_ok=True)
        crashlog._last.clear()

    def finish(self) -> None:
        self.ctl.document.modified = False
        self.win.close()
        self.pump()
        log = self.crash_log()
        assert not log, f"erreurs imprévues :\n{log}"
        assert not self.boxes, f"boîtes modales affichées : {self.boxes}"
        print("SCENARIO_OK")
