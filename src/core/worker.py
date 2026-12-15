"""Processus de calcul : exports et projections hors du programme principal.

OpenCASCADE garde le verrou de Python pendant ses calculs : dans un simple fil d'exécution, une projection de plusieurs
secondes figerait quand même la fenêtre. Ici le calcul vit dans un second processus, qu'on peut tuer pour annuler et dont un
plantage natif n'emporte pas SnapBox.

Le processus reste en vie entre deux demandes : les pièces déjà lues et maillées resservent au calcul suivant.
"""
from __future__ import annotations

import os
import pickle
import subprocess
import sys
import threading
import time
import uuid
from multiprocessing.connection import Client, Connection, Listener
from pathlib import Path
from typing import Any, Callable

from .paths import is_frozen

FLAG = "--worker"
KEY_VARIABLE = "SNAPBOX_WORKER_KEY"
START_TIMEOUT = 60.0

Progress = Callable[[float, str], None]


class WorkerError(RuntimeError):
    """Le calcul a échoué ; le message est destiné à l'utilisateur."""


class Cancelled(Exception):
    """La demande a été annulée par l'utilisateur."""


def partial_path(path: Path | str) -> Path:
    """Fichier en cours d'écriture, renommé une fois complet : un export annulé n'abîme pas la version précédente."""
    path = Path(path)
    return path.with_name(f"~{path.name}.tmp")


class Worker:
    """Côté programme principal. ``run`` bloque : l'appeler depuis un fil dédié (``src.ui.background``)."""

    def __init__(self) -> None:
        self._process: subprocess.Popen | None = None
        self._link: Connection | None = None
        self._busy = threading.Lock()
        self._token = threading.Event()  # annulation de la demande en cours
        self._known: set[str] = set()  # géométries importées déjà transmises

    # ---------------------------------------------------------------- vie du processus
    def _start(self, token: threading.Event) -> None:
        if self._process is not None and self._process.poll() is None and self._link is not None:
            return
        self.stop()
        name = f"snapbox-{uuid.uuid4().hex}"
        address = rf"\\.\pipe\{name}" if sys.platform == "win32" else f"/tmp/{name}"
        key = os.urandom(32)
        command = [sys.executable, FLAG, address] if is_frozen() else [sys.executable, "-m", "src.main", FLAG, address]
        env = {**os.environ, KEY_VARIABLE: key.hex()}
        root = None if is_frozen() else os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        self._process = subprocess.Popen(command, cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        limit = time.monotonic() + START_TIMEOUT
        while True:
            try:
                self._link = Client(address, authkey=key)
                return
            except OSError:  # le canal n'est pas encore ouvert de l'autre côté
                if token.is_set():
                    raise Cancelled from None
                if self._process.poll() is not None or time.monotonic() > limit:
                    self.stop()
                    raise WorkerError("le processus de calcul n'a pas pu démarrer") from None
                time.sleep(0.02)

    def stop(self) -> None:
        """Arrête le processus de calcul, au milieu d'un calcul s'il le faut."""
        process, link = self._process, self._link
        self._process = self._link = None
        self._known = set()
        if process is not None and process.poll() is None:
            process.kill()
            try:
                process.wait(5.0)
            except subprocess.TimeoutExpired:
                pass
        if link is not None:
            link.close()

    def cancel(self, token: threading.Event | None = None) -> None:
        """Interrompt la demande portant ``token`` (défaut : celle en cours) : son ``run`` lève :class:`Cancelled`. Une demande qui
        attend encore son tour est annulée aussi, sans toucher à celle qui la précède."""
        token = token or self._token
        token.set()
        if token is not self._token:
            return
        process = self._process
        if process is not None and process.poll() is None:
            process.kill()

    # ---------------------------------------------------------------- demandes
    def _message(self, task: str, payload: dict[str, Any]) -> bytes:
        """Demande à envoyer, sans les géométries que le processus connaît déjà (plusieurs mégaoctets chacune)."""
        state = payload.get("state")
        if state is not None:
            fresh = {k: v for k, v in state["shapes"].items() if k not in self._known}
            self._known |= set(fresh)
            payload = {**payload, "state": {**state, "shapes": fresh}}
        return pickle.dumps((task, payload), pickle.HIGHEST_PROTOCOL)

    def run(self, task: str, payload: dict[str, Any], progress: Progress | None = None, token: threading.Event | None = None) -> Any:
        """Exécute ``task`` (voir ``src.core.tasks``) et rend son résultat."""
        token = token or threading.Event()
        with self._busy:
            self._token = token
            if token.is_set():
                raise Cancelled
            try:
                self._start(token)
                if token.is_set():
                    raise Cancelled
                self._link.send_bytes(self._message(task, payload))
                while True:
                    kind, *content = pickle.loads(self._link.recv_bytes())
                    if kind == "progress":
                        if progress is not None:
                            progress(*content)
                    elif kind == "done":
                        return content[0]
                    else:
                        raise WorkerError(content[0])
            except (EOFError, OSError, BrokenPipeError) as exc:
                self.stop()
                if token.is_set():
                    raise Cancelled from None
                raise WorkerError("le calcul s'est interrompu brutalement ; SnapBox continue de fonctionner") from exc


# ---------------------------------------------------------------------- côté processus de calcul
def serve(address: str) -> int:
    """Boucle du processus de calcul : se termine quand SnapBox ferme le canal ou disparaît."""
    key = bytes.fromhex(os.environ.pop(KEY_VARIABLE, ""))
    orphan = threading.Timer(START_TIMEOUT, os._exit, (1,))  # SnapBox fermé avant même de se connecter
    orphan.daemon = True
    orphan.start()
    with Listener(address, authkey=key) as listener, listener.accept() as link:
        orphan.cancel()
        from . import tasks  # OpenCASCADE : une seconde de chargement, pendant que la demande arrive

        last: list[Any] = [0.0, ""]

        def progress(fraction: float, text: str) -> None:
            now, stage = time.monotonic(), text.split(" (")[0]
            if now - last[0] > 0.04 or stage != last[1]:  # une étape longue doit être annoncée avant de commencer
                last[:] = [now, stage]
                link.send_bytes(pickle.dumps(("progress", float(fraction), text)))

        while True:
            try:
                task, payload = pickle.loads(link.recv_bytes())
            except (EOFError, OSError):
                return 0
            try:
                answer = ("done", tasks.TASKS[task](payload, progress))
            except Exception as exc:
                answer = ("error", tasks.explain(task, exc))
            try:
                link.send_bytes(pickle.dumps(answer, pickle.HIGHEST_PROTOCOL))
            except (EOFError, OSError, BrokenPipeError):
                return 0
