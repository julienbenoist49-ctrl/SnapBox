"""Calculs longs sans figer la fenêtre : un fil (``QThread``) attend le processus de calcul et relaie sa progression."""
from __future__ import annotations

import threading
from typing import Any

from PySide6.QtCore import QThread, Signal

from ..core import crashlog
from ..core.worker import Cancelled, Worker, WorkerError, partial_path


class Job(QThread):
    """Une demande au processus de calcul. Un seul des signaux ``succeeded``, ``failed`` ou ``stopped`` est émis à la fin."""

    progressed = Signal(float, str)
    succeeded = Signal(object)
    failed = Signal(str)
    stopped = Signal()

    def __init__(self, worker: Worker, task: str, payload: dict[str, Any], parent=None):
        super().__init__(parent)
        self._worker, self._task, self._payload = worker, task, payload
        self._token = threading.Event()

    def run(self) -> None:
        try:
            result = self._worker.run(self._task, self._payload, self.progressed.emit, self._token)
        except Cancelled:
            self._clean()
            self.stopped.emit()
        except WorkerError as exc:
            self._clean()
            self.failed.emit(str(exc))
        except Exception as exc:
            crashlog.log_exception(f"Calcul en arrière-plan ({self._task})", exc, notify=False)
            self.failed.emit(crashlog.summary(exc))
        else:
            self.succeeded.emit(result)

    def _clean(self) -> None:
        """Retire le fichier commencé par un export interrompu."""
        if "path" in self._payload:
            try:
                partial_path(self._payload["path"]).unlink(missing_ok=True)
            except OSError:
                pass

    def cancel(self) -> None:
        self._worker.cancel(self._token)
