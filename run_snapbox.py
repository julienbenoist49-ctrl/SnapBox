"""Lanceur SnapBox (script d'entrée PyInstaller et lancement direct)."""
import sys
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from src.main import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
