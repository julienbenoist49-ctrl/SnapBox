"""Journal des erreurs inattendues (``crash.log``) et notification discrète, sans dépendance à Qt.

Principe : une exception imprévue ne ferme jamais SnapBox. Elle est écrite avec sa pile dans
``crash.log`` puis résumée à l'utilisateur par le *notificateur* enregistré par l'interface
(message dans la barre d'état). Les erreurs répétées à l'identique (survol, rendu) ne sont
journalisées qu'une fois par période pour ne pas saturer le fichier.
"""
from __future__ import annotations

import functools
import sys
import time
import traceback
from typing import Any, Callable

from .paths import get_crash_log_path

MAX_LOG_BYTES = 2_000_000
REPEAT_SECONDS = 5.0

_notifier: Callable[[str], None] | None = None
_last: dict[str, float] = {}


def set_notifier(fn: Callable[[str], None] | None) -> None:
    """Enregistre la fonction d'affichage (barre d'état) ; ``None`` pour la retirer."""
    global _notifier
    _notifier = fn


def has_notifier() -> bool:
    return _notifier is not None


def _append(text: str) -> None:
    path = get_crash_log_path()
    try:
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            path.replace(path.with_suffix(".old.log"))
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)
    except OSError:
        pass
    if sys.stderr is not None:
        try:
            sys.stderr.write(text)
        except (OSError, ValueError):
            pass


def log_exception(context: str, exc: BaseException, notify: bool = True) -> bool:
    """Journalise ``exc`` ; retourne ``False`` si la même erreur vient déjà d'être signalée."""
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    signature = f"{context}|{tb}"
    now = time.monotonic()
    if now - _last.get(signature, -1e9) < REPEAT_SECONDS:
        return False
    if len(_last) > 200:
        _last.clear()
    _last[signature] = now
    _append(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {context}\n{tb}\n")
    if notify and _notifier is not None:
        try:
            _notifier(f"⚠ {context} : {summary(exc)} — détails dans crash.log")
        except Exception:  # la notification ne doit jamais provoquer une seconde erreur
            pass
    return True


def summary(exc: BaseException) -> str:
    text = str(exc).strip().splitlines()
    return (text[0] if text else type(exc).__name__)[:160]


def guarded(context: str, default: Any = None):
    """Décorateur des points d'entrée (événements, slots, rendu) : l'erreur est journalisée, jamais propagée."""

    def wrap(fn):
        @functools.wraps(fn)
        def inner(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Exception as exc:
                log_exception(context, exc)
                return default

        return inner

    return wrap
