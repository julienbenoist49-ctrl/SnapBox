"""Démarrage sans « Ne répond pas » : les gros modules (OpenCascade, VTK, moteur de SnapBox) se chargent dans un fil séparé
pendant que la boucle Qt continue de répondre et que l'écran de chargement s'anime.

Au tout premier lancement, Windows lit et fait analyser par l'antivirus plusieurs centaines de Mo de DLL : sur un PC lent, cela
dépasse les 5 secondes sans réponse au bout desquelles il grise la fenêtre. Seuls des modules sans objet Qt passent par ici ;
ceux de l'interface restent importés dans le fil principal.
"""
from __future__ import annotations

import importlib
import threading
import time
from typing import Callable

from PySide6.QtWidgets import QApplication

BEAT = 0.015  # s entre deux passages dans la boucle Qt pendant une attente

#: modules lourds, dans l'ordre du chargement ; ``..`` = paquet ``src``
ENGINE = ("..core.geometry", "..render.scene")
#: ce que la fenêtre principale importera ensuite, sans aucun widget
SUPPORT = (
    "..core.library", "..core.samples", "..core.thumbnail", "..core.step_io", "..core.project", "..core.document", "..core.workshop",
    "..core.snapslide", "..core.layout_tools", "..core.exporters", "..core.tasks", "..core.footprint", "..core.mount_detect",
    "vtkmodules.vtkRenderingContext2D", "vtkmodules.vtkInteractionWidgets", "vtkmodules.vtkRenderingAnnotation",
)


def run_alive(fn: Callable[[], object], tick: Callable[[], None] | None = None):
    """Exécute ``fn`` dans un fil séparé en laissant vivre la boucle Qt ; rend son résultat ou relance son exception ici.
    ``fn`` ne doit toucher à aucun objet Qt."""
    box: dict[str, object] = {}

    def work() -> None:
        try:
            box["result"] = fn()
        except BaseException as exc:  # relancée dans le fil principal, comme un appel direct
            box["error"] = exc

    thread = threading.Thread(target=work, name="demarrage", daemon=True)
    thread.start()
    while thread.is_alive():
        if tick is not None:
            tick()
        QApplication.processEvents()
        thread.join(BEAT)
    if "error" in box:
        raise box["error"]
    return box.get("result")


def load(modules: tuple[str, ...]) -> None:
    for name in modules:
        importlib.import_module(name, __package__)


def wait_exposed(window, timeout: float = 1.0) -> None:
    """Attend que la fenêtre soit vraiment à l'écran avant de retirer l'écran de chargement."""
    end = time.perf_counter() + timeout
    while time.perf_counter() < end:
        QApplication.processEvents()
        handle = window.windowHandle()
        if handle is not None and handle.isExposed():
            return
        time.sleep(0.01)
