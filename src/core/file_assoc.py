"""Association portable des fichiers SnapBox dans l'Explorateur Windows (``HKEY_CURRENT_USER\\Software\\Classes``, sans droits
administrateur) : projets ``.sasm``, Pack & Go ``.sasmz`` et composants ``.scmp`` s'ouvrent dans SnapBox par un double-clic.

Vérification au démarrage (version portable seulement : en développement, ``python.exe`` ne doit jamais devenir l'application des
projets) : SnapBox reprend l'association si elle manque, si le SnapBox enregistré n'existe plus (dossier déplacé, clé USB) ou s'il
est plus ancien. Une autre copie encore présente, de même version ou plus récente, la garde : deux versions côte à côte ne se la
disputent pas à chaque lancement. Une extension prise par une autre application n'est reprise que par le bouton des Paramètres.
Sans Qt ; le registre est passé en paramètre (registre en mémoire dans les tests)."""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

CLASSES = r"Software\Classes"
#: extension -> (identifiant de type, description dans l'Explorateur)
EXTENSIONS: dict[str, tuple[str, str]] = {
    ".sasm": ("SnapBox.Project", "Projet d'assemblage SnapBox"),
    ".sasmz": ("SnapBox.PackAndGo", "Projet SnapBox autonome (Pack & Go)"),
    ".scmp": ("SnapBox.Component", "Composant de bibliothèque SnapBox"),
}
VERSION_VALUE = "SnapBoxVersion"
SHCNE_ASSOCCHANGED = 0x08000000


class MemoryRegistry:
    """Registre en mémoire (tests) : mêmes opérations que :class:`WinRegistry`."""

    def __init__(self):
        self.values: dict[tuple[str, str], str] = {}

    def get(self, path: str, name: str = "") -> str | None:
        return self.values.get((path.lower(), name))

    def set(self, path: str, name: str, value: str) -> None:
        self.values[(path.lower(), name)] = value


class WinRegistry:
    """``HKEY_CURRENT_USER`` : aucun droit administrateur."""

    def get(self, path: str, name: str = "") -> str | None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
                value = winreg.QueryValueEx(key, name)[0]
        except OSError:
            return None
        return None if value is None else str(value)

    def set(self, path: str, name: str, value: str) -> None:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_WRITE) as key:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)


@dataclass
class Binding:
    """Ce que le registre dit d'une extension."""

    extension: str
    progid: str | None  # type associé à l'extension (None : aucun)
    exe: str | None  # programme qui ouvre ce type
    version: str | None

    @property
    def ours(self) -> bool:
        return self.progid == EXTENSIONS[self.extension][0]

    @property
    def foreign(self) -> bool:
        return bool(self.progid) and not self.progid.startswith("SnapBox.")


def portable_exe() -> Path | None:
    """``SnapBox.exe`` en cours d'exécution ; ``None`` hors version portable (lancement par Python)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve()
    return None


def command(exe: Path | str) -> str:
    return f'"{exe}" "%1"'


def exe_of(cmd: str | None) -> str | None:
    if not cmd:
        return None
    m = re.match(r'\s*"([^"]+)"', cmd) or re.match(r"\s*(\S+)", cmd)
    return m.group(1) if m else None


def version_tuple(v: str | None) -> tuple[int, ...]:
    try:
        return tuple(int(p) for p in re.findall(r"\d+", v or ""))
    except ValueError:
        return ()


def _same(a: str | os.PathLike | None, b: str | os.PathLike | None) -> bool:
    return a is not None and b is not None and os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def inspect(reg) -> list[Binding]:
    out = []
    for ext, (progid, _desc) in EXTENSIONS.items():
        current = reg.get(rf"{CLASSES}\{ext}", "")
        target = current or progid
        cmd = reg.get(rf"{CLASSES}\{target}\shell\open\command", "")
        out.append(Binding(ext, current or None, exe_of(cmd), reg.get(rf"{CLASSES}\{target}", VERSION_VALUE)))
    return out


def needs_update(reg, exe: Path | str, version: str, exists=os.path.exists) -> list[str]:
    """Extensions à (ré)associer à ``exe`` au démarrage, d'après les règles du module."""
    todo = []
    for b in inspect(reg):
        if b.foreign:
            continue  # une autre application : seul le bouton des Paramètres la reprend
        if b.progid is None or b.exe is None:
            todo.append(b.extension)
        elif _same(b.exe, exe):
            if b.version != version or not b.ours:
                todo.append(b.extension)  # même dossier, nouvelle version : on met la description et la version à jour
        elif not exists(b.exe):
            todo.append(b.extension)  # dossier portable déplacé, clé USB retirée
        elif version_tuple(b.version) < version_tuple(version):
            todo.append(b.extension)  # une copie plus ancienne cède la place
    return todo


def register(reg, exe: Path | str, version: str, extensions=None) -> list[str]:
    """Associe ``extensions`` (toutes par défaut) à ``exe`` : icône, commande d'ouverture, description."""
    exe = str(exe)
    done = []
    for ext in extensions or list(EXTENSIONS):
        progid, desc = EXTENSIONS[ext]
        base = rf"{CLASSES}\{progid}"
        reg.set(base, "", desc)
        reg.set(base, VERSION_VALUE, version)
        reg.set(rf"{base}\DefaultIcon", "", f'"{exe}",0')
        reg.set(rf"{base}\shell", "", "open")
        reg.set(rf"{base}\shell\open", "", "Ouvrir avec SnapBox")
        reg.set(rf"{base}\shell\open\command", "", command(exe))
        reg.set(rf"{CLASSES}\{ext}", "", progid)
        reg.set(rf"{CLASSES}\{ext}\OpenWithProgids", progid, "")
        done.append(ext)
    return done


def notify_shell() -> None:
    """Prévient l'Explorateur : les icônes et le double-clic changent sans fermer la session."""
    try:
        import ctypes

        ctypes.windll.shell32.SHChangeNotify(SHCNE_ASSOCCHANGED, 0, None, None)
    except Exception:
        pass


def describe(reg, exe: Path | str | None) -> str:
    """État lisible pour les Paramètres."""
    lines = []
    for b in inspect(reg):
        if b.progid is None or b.exe is None:
            state = "non associé"
        elif b.foreign:
            state = f"associé à une autre application ({b.progid})"
        elif exe is not None and _same(b.exe, exe):
            state = "associé à ce SnapBox"
        else:
            state = f"associé à {b.exe} (version {b.version or '?'})"
        lines.append(f"{b.extension} : {state}")
    return "\n".join(lines)


def check_at_startup(settings, version: str, reg=None, exe: Path | None = None) -> str | None:
    """Vérification silencieuse au démarrage ; message pour la barre d'état si quelque chose a changé. Jamais d'exception."""
    try:
        exe = exe or portable_exe()
        if exe is None or not getattr(settings, "check_file_associations", True):
            return None
        if reg is None:
            if sys.platform != "win32":
                return None
            reg = WinRegistry()
        todo = needs_update(reg, exe, version)
        if not todo:
            return None
        done = register(reg, exe, version, todo)
        if isinstance(reg, WinRegistry):
            notify_shell()
        return f"Fichiers {', '.join(done)} associés à ce SnapBox ({Path(exe).parent})"
    except Exception as exc:
        from . import crashlog

        crashlog.log_exception("Association des fichiers", exc, notify=False)
        return None
