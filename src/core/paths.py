"""Résolution centralisée des chemins de SnapBox (portable, sans installation).

Règles :
- ``get_app_root()`` : dossier de ``SnapBox.exe`` une fois compilé, racine du dépôt sinon ;
- ``settings.json`` vit à la racine de l'application ;
- les ressources (``assets/palettes``, ``assets/standards``) sont résolues depuis la racine
  de l'application, avec repli sur le dossier interne de PyInstaller ;
- la bibliothèque de composants est configurable (dossier local, lecteur mappé ou UNC) avec
  repli gracieux vers ``<app>/lib`` si le partage réseau est indisponible.
"""
from __future__ import annotations

import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "SnapBox"
APP_VERSION = "0.1.0"

#: délai maximal (s) pour tester l'accès à un partage réseau avant de basculer en repli.
NETWORK_TIMEOUT_S = 3.0


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_app_root() -> Path:
    """Racine de l'application : dossier de l'exécutable figé, sinon racine du dépôt."""
    override = os.environ.get("SNAPBOX_APP_ROOT")
    if override:
        return Path(override).resolve()
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def get_bundle_root() -> Path:
    """Dossier interne des ressources embarquées par PyInstaller (``_internal``)."""
    if is_frozen():
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parents[2]


def get_settings_path() -> Path:
    return get_app_root() / "settings.json"


def _resource_dir(*parts: str) -> Path:
    primary = get_app_root().joinpath(*parts)
    if primary.exists():
        return primary
    bundled = get_bundle_root().joinpath(*parts)
    if bundled.exists():
        return bundled
    repo = Path(__file__).resolve().parents[2].joinpath(*parts)
    if repo.exists():
        return repo
    return primary


def get_assets_dir() -> Path:
    return _resource_dir("assets")


def get_palettes_dir() -> Path:
    return _resource_dir("assets", "palettes")


def get_standards_dir() -> Path:
    return _resource_dir("assets", "standards")


def get_icons_dir() -> Path:
    return _resource_dir("assets", "icons")


def get_default_library_dir() -> Path:
    return get_app_root() / "lib"


def get_cache_dir() -> Path:
    path = get_app_root() / "cache"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        import tempfile

        path = Path(tempfile.gettempdir()) / "SnapBox-cache"
        path.mkdir(parents=True, exist_ok=True)
    return path


def get_crash_log_path() -> Path:
    return get_app_root() / "crash.log"


def resolve_user_path(value: str | os.PathLike | None, default: Path | None = None) -> Path:
    """Résout un chemin saisi par l'utilisateur.

    - vide -> ``default`` (ou ``<app>/lib``) ;
    - relatif (``./lib``) -> relatif à ``get_app_root()`` ;
    - absolu, lecteur mappé (``Z:\\...``) ou UNC (``\\\\serveur\\partage``) -> tel quel.
    """
    if value is None or str(value).strip() == "":
        return default if default is not None else get_default_library_dir()
    raw = os.path.expandvars(os.path.expanduser(str(value).strip()))
    if is_unc_path(raw):
        return Path(raw)
    p = Path(raw)
    if p.is_absolute():
        return p
    return (get_app_root() / p).resolve()


def is_unc_path(value: str | os.PathLike) -> bool:
    text = str(value)
    return text.startswith("\\\\") or text.startswith("//")


def is_network_path(value: str | os.PathLike) -> bool:
    """Vrai pour un chemin UNC ou un lecteur réseau mappé (Windows)."""
    text = str(value)
    if is_unc_path(text):
        return True
    if sys.platform == "win32" and len(text) >= 2 and text[1] == ":":
        try:
            import ctypes

            drive_type = ctypes.windll.kernel32.GetDriveTypeW(f"{text[0]}:\\")
            return drive_type == 4  # DRIVE_REMOTE
        except Exception:  # pragma: no cover - dépend de l'OS
            return False
    return False


def _run_with_timeout(func, timeout: float):
    result: dict = {}

    def target():
        try:
            result["value"] = func()
        except Exception as exc:  # pragma: no cover - remonté à l'appelant
            result["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise TimeoutError(f"délai de {timeout:.0f} s dépassé")
    if "error" in result:
        raise result["error"]
    return result.get("value")


@dataclass
class AccessReport:
    path: Path
    ok: bool
    writable: bool
    message: str
    is_network: bool = False


def check_dir_access(path: Path, create: bool = False, timeout: float = NETWORK_TIMEOUT_S) -> AccessReport:
    """Teste l'accès à un dossier (avec délai borné pour les partages réseau)."""
    network = is_network_path(path)

    def probe():
        if create:
            path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            return False, False
        writable = os.access(path, os.W_OK)
        return True, writable

    try:
        ok, writable = _run_with_timeout(probe, timeout)
    except TimeoutError as exc:
        return AccessReport(path, False, False, f"Partage indisponible ({exc})", network)
    except OSError as exc:
        return AccessReport(path, False, False, f"Accès impossible : {exc}", network)
    if not ok:
        return AccessReport(path, False, False, "Dossier introuvable", network)
    msg = "Accès en lecture/écriture" if writable else "Accès en lecture seule"
    return AccessReport(path, True, writable, msg, network)


@dataclass
class LibraryLocation:
    path: Path
    configured: Path
    is_fallback: bool
    is_network: bool
    read_only: bool
    message: str


def get_library_location(settings=None) -> LibraryLocation:
    """Résout la bibliothèque active à partir de ``settings.json`` avec repli gracieux."""
    from .settings import load_settings

    s = settings if settings is not None else load_settings()
    default = get_default_library_dir()
    configured = resolve_user_path(s.library_path, default)
    is_default = configured.resolve() == default.resolve() if not is_unc_path(configured) else False
    report = check_dir_access(configured, create=is_default)
    if report.ok:
        read_only = bool(s.library_read_only) or not report.writable
        return LibraryLocation(configured, configured, False, report.is_network, read_only, report.message)
    fallback = check_dir_access(default, create=True)
    message = f"{report.message} : repli sur {default}"
    return LibraryLocation(default, configured, True, report.is_network, not fallback.writable, message)


def get_library_dir(settings=None) -> Path:
    """Dossier de bibliothèque actif (``library_path`` de ``settings.json``)."""
    return get_library_location(settings).path
