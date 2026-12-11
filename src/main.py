"""Point d'entrée SnapBox : ``python -m src.main`` (ou ``SnapBox.exe`` une fois packagé)."""
from __future__ import annotations

import faulthandler
import os
import sys
import traceback


def _install_crash_log() -> None:
    from src.core.paths import get_crash_log_path

    log_path = get_crash_log_path()

    def hook(exc_type, exc, tb):
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(text + "\n")
        except OSError:
            pass
        if sys.stderr is not None:
            sys.stderr.write(text)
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
    from src.ui.app import run

    return run(argv)


if __name__ == "__main__":
    sys.exit(main())
