"""Point d'entrée SnapBox : ``python -m src.main`` (ou ``SnapBox.exe`` une fois packagé)."""
from __future__ import annotations

import faulthandler
import os
import sys


def _install_crash_log() -> None:
    from src.core import crashlog
    from src.core.paths import get_crash_log_path

    log_path = get_crash_log_path()

    def hook(exc_type, exc, tb):
        """Exception non interceptée (slot Qt, événement) : journal + alerte discrète, l'application reste ouverte."""
        exc = exc if exc is not None else exc_type()
        if exc.__traceback__ is None:
            exc = exc.with_traceback(tb)
        crashlog.log_exception("Erreur inattendue", exc)
        if crashlog.has_notifier():
            return
        # l'interface n'est pas encore construite : la barre d'état n'existe pas, on prévient par une boîte
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox

            if QApplication.instance() is not None:
                QMessageBox.critical(None, "SnapBox — erreur inattendue",
                                     f"{exc_type.__name__} : {exc}\n\nDétails enregistrés dans :\n{log_path}")
        except Exception:
            pass

    sys.excepthook = hook
    try:
        fh = open(log_path.with_name("crash_native.log"), "a", encoding="utf-8")
        faulthandler.enable(fh)
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    # exécutable fenêtré : stdout/stderr peuvent être None
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")
    _install_crash_log()
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["--worker"]:  # processus de calcul des exports : ni fenêtre, ni paramètres
        from src.core.worker import serve

        return serve(args[1])
    from src.ui.app import run

    return run(argv)


if __name__ == "__main__":
    sys.exit(main())
