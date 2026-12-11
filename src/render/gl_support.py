"""Compatibilité OpenGL : repli automatique après un plantage du pilote graphique.

Certains pilotes (ex. anciens pilotes Intel HD/Iris) plantent de façon native à la création du contexte OpenGL de
VTK. Un tel plantage ne peut pas être intercepté en Python : SnapBox pose donc un **témoin** (fichier
``gl_init.pending`` à côté de ``settings.json``) juste avant l'initialisation OpenGL du viewport et le retire dès le
premier rendu réussi. Si le témoin est encore présent au lancement suivant, le mode qui a planté est abandonné au
profit du suivant :

1. ``gpu``        : carte graphique, anticrénelage MSAA ×4 ;
2. ``gpu_nomsaa`` : carte graphique sans MSAA (FXAA seul) ;
3. ``software``   : rendu logiciel Mesa (``opengl32sw.dll`` fourni par PySide6), toujours disponible.

Le mode de repli est mémorisé dans ``settings.json`` (``display.gl_fallback``). Il peut être forcé dans
Paramètres ▸ Navigation 3D (``display.render_backend``) ou par la variable d'environnement ``SNAPBOX_GL`` ;
choisir « Automatique » dans les paramètres efface le repli mémorisé.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

MODES = ("gpu", "gpu_nomsaa", "software")
MODE_LABELS = {"gpu": "carte graphique (MSAA)", "gpu_nomsaa": "carte graphique sans MSAA",
               "software": "rendu logiciel Mesa"}
_STATE = {"mode": "gpu", "software_loaded": False, "message": "", "pending": False}


def current_mode() -> str:
    return _STATE["mode"]


def status_message() -> str:
    return _STATE["message"]


def multisamples(default: int = 4) -> int:
    """Nombre d'échantillons MSAA à demander aux fenêtres de rendu VTK selon le mode retenu."""
    return default if _STATE["mode"] == "gpu" else 0


# ---------------------------------------------------------------------------------------------- Mesa
def software_dll() -> Path | None:
    try:
        import PySide6

        p = Path(PySide6.__file__).resolve().parent / "opengl32sw.dll"
        return p if p.is_file() else None
    except Exception:
        return None


def enable_software_gl() -> bool:
    """Charge Mesa sous le nom ``opengl32.dll`` AVANT toute création de contexte OpenGL : le chargeur Windows
    réutilise alors ce module pour les importations de ``opengl32.dll`` faites par VTK (ce n'est pas une KnownDLL)."""
    if _STATE["software_loaded"]:
        return True
    if os.name != "nt":
        return False
    src = software_dll()
    if src is None:
        return False
    import ctypes

    from ..core.paths import get_cache_dir

    candidates = [get_cache_dir() / "mesa", Path(os.environ.get("TEMP", str(Path.home()))) / "SnapBox_mesa"]
    for d in candidates:
        try:
            d.mkdir(parents=True, exist_ok=True)
            dst = d / "opengl32.dll"
            if not dst.exists() or dst.stat().st_size != src.stat().st_size:
                shutil.copy2(src, dst)
            ctypes.WinDLL(str(dst))
            _STATE["software_loaded"] = True
            return True
        except OSError:
            continue
    return False


# ---------------------------------------------------------------------------------------------- témoin
def _marker() -> Path:
    from ..core.paths import get_settings_path

    return get_settings_path().with_name("gl_init.pending")


def begin_gl_init() -> None:
    """À appeler juste avant la première initialisation OpenGL du processus."""
    if _STATE["pending"]:
        return
    try:
        _marker().write_text(_STATE["mode"], encoding="utf-8")
        _STATE["pending"] = True
    except OSError:
        pass  # dossier en lecture seule : pas de protection, mais pas d'erreur


def end_gl_init() -> None:
    """À appeler après le premier rendu réussi."""
    if not _STATE["pending"]:
        return
    _STATE["pending"] = False
    try:
        _marker().unlink(missing_ok=True)
    except OSError:
        pass


def choose_mode(settings) -> str:
    """Détermine et applique le mode de rendu au démarrage, avant toute création de contexte OpenGL.

    Retourne le mode retenu ; ``settings`` est modifié si un repli vient d'être décidé (à sauvegarder)."""
    d = settings.display
    forced = os.environ.get("SNAPBOX_GL", "").strip().lower() or getattr(d, "render_backend", "auto")
    crashed = None
    try:
        m = _marker()
        if m.exists():
            crashed = m.read_text(encoding="utf-8").strip() or "gpu"
            m.unlink(missing_ok=True)
    except OSError:
        pass
    if forced in MODES:
        apply_mode(forced)
        return _STATE["mode"]
    mode = d.gl_fallback if d.gl_fallback in MODES else "gpu"
    if crashed in MODES:
        nxt = MODES[min(MODES.index(crashed) + 1, len(MODES) - 1)]
        if MODES.index(nxt) > MODES.index(mode):
            mode = nxt
            d.gl_fallback = mode
    apply_mode(mode)
    if crashed in MODES and _STATE["mode"] != "gpu":
        _STATE["message"] = (f"Le précédent démarrage s'est interrompu pendant l'initialisation graphique "
                             f"({MODE_LABELS[crashed]}). Mode de compatibilité activé : {MODE_LABELS[_STATE['mode']]}. "
                             "Mettez à jour le pilote graphique puis choisissez « Automatique » dans "
                             "Paramètres ▸ Navigation 3D.")
    return _STATE["mode"]


def apply_mode(mode: str) -> None:
    _STATE["mode"] = mode if mode in MODES else "gpu"
    _STATE["message"] = ""
    if _STATE["mode"] == "software" and not enable_software_gl():
        _STATE["mode"] = "gpu_nomsaa"
