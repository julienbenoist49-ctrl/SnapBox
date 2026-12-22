"""Verrous d'édition des composants d'une bibliothèque partagée (sans Qt).

Quand un collègue ouvre un composant dans l'éditeur, SnapBox pose ``<bibliothèque>/.locks/<uuid>.lock`` (création exclusive,
JSON : utilisateur, poste, processus, heure). Tant qu'il existe, les autres postes ne peuvent ni compiler, ni modifier les
propriétés, ni supprimer ce composant : ils reçoivent « … est en cours de modification par … ». Le détenteur rafraîchit
la date du fichier (:meth:`EditLocks.touch`, chaque minute) ; un verrou laissé par un plantage ou une coupure réseau est
périmé au bout de :data:`STALE_SECONDS`, ou aussitôt sur le même poste si son processus n'existe plus.

Aucun réglage : c'est transparent. Une bibliothèque en lecture seule, ou un dossier où l'on ne peut pas écrire, n'a pas
de verrou (on ne peut pas y écrire de toute façon).
"""
from __future__ import annotations

import getpass
import json
import os
import platform
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

FOLDER = ".locks"  # ignoré par l'inventaire (nom commençant par un point, aucun .scmp)
STALE_SECONDS = 5 * 60.0
HEARTBEAT_MS = 60_000


def _user() -> str:
    try:
        return getpass.getuser() or "?"
    except Exception:
        return os.environ.get("USERNAME", "?")


def _computer() -> str:
    return os.environ.get("COMPUTERNAME") or platform.node() or "?"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes

        k32 = ctypes.windll.kernel32
        handle = k32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
            return bool(ok) and code.value == 259  # STILL_ACTIVE
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@dataclass
class LockInfo:
    user: str
    computer: str
    pid: int
    since: str  # ISO local
    name: str = ""
    age: float = 0.0  # secondes depuis le dernier signe de vie

    def mine(self) -> bool:
        return self.pid == os.getpid() and self.computer.lower() == _computer().lower() and self.user.lower() == _user().lower()

    def stale(self) -> bool:
        if self.age > STALE_SECONDS:
            return True
        return self.computer.lower() == _computer().lower() and not _pid_alive(self.pid)

    def who(self) -> str:
        try:
            hour = datetime.fromisoformat(self.since).strftime("%H:%M")
        except ValueError:
            hour = "?"
        return f"{self.user} (poste {self.computer}) depuis {hour}"

    def message(self, label: str = "") -> str:
        what = f"« {label or self.name or 'Ce composant'} »"
        return (f"{what} est en cours de modification par {self.who()}. Réessayez quand il aura fini : "
                "vous pouvez le consulter et l'utiliser, mais pas le modifier pour l'instant.")


class EditLocks:
    """Verrous d'une bibliothèque (``library.locks``)."""

    def __init__(self, library):
        self.library = library
        self.held: set[str] = set()  # verrous posés par ce processus

    @property
    def directory(self) -> Path:
        return Path(self.library.directory) / FOLDER

    def _path(self, uid: str) -> Path:
        return self.directory / f"{uid}.lock"

    def holder(self, uid: str) -> LockInfo | None:
        """Qui modifie ce composant en ce moment (``None`` : personne, ou un verrou périmé)."""
        if self.library.read_only:
            return None
        path = self._path(uid)
        try:
            st = path.stat()
            data = json.loads(path.read_text(encoding="utf-8"))
            info = LockInfo(str(data.get("user", "?")), str(data.get("computer", "?")), int(data.get("pid", 0)),
                            str(data.get("since", "")), str(data.get("name", "")), max(0.0, time.time() - st.st_mtime))
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError):
            return None  # verrou illisible (écriture en cours, fichier abîmé) : on ne bloque personne pour ça
        return None if info.stale() else info

    def other(self, uid: str) -> LockInfo | None:
        """Le verrou d'un autre poste ou d'un autre SnapBox, s'il y en a un de valide."""
        info = self.holder(uid)
        return None if info is None or info.mine() else info

    def acquire(self, uid: str, name: str = "") -> LockInfo | None:
        """Réserve le composant ; retourne le verrou d'un autre s'il est déjà pris (rien n'est alors changé)."""
        if self.library.read_only:
            return None
        busy = self.other(uid)
        if busy is not None:
            return busy
        payload = json.dumps({"user": _user(), "computer": _computer(), "pid": os.getpid(),
                              "since": datetime.now().isoformat(timespec="seconds"), "name": name}, ensure_ascii=False)
        path = self._path(uid)
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            try:
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                # le nôtre, ou un périmé : on le remplace ; un autre l'a pris entre-temps : on s'arrête
                busy = self.other(uid)
                if busy is not None:
                    return busy
                tmp = path.with_suffix(f".{os.getpid()}.tmp")
                tmp.write_text(payload, encoding="utf-8")
                os.replace(tmp, path)
            else:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(payload)
        except OSError:
            return None  # dossier non inscriptible : pas de verrou, l'écriture du .scmp dira ce qu'il en est
        self.held.add(uid)
        return None

    def touch(self, uid: str) -> None:
        """Signe de vie du détenteur : le verrou n'est pas périmé tant que l'éditeur est ouvert."""
        if uid in self.held:
            try:
                os.utime(self._path(uid))
            except OSError:
                pass

    def release(self, uid: str) -> None:
        if uid not in self.held:
            return
        self.held.discard(uid)
        info = self.holder(uid)
        if info is not None and not info.mine():
            return  # repris par un autre après péremption : ne pas lui retirer
        try:
            self._path(uid).unlink()
        except OSError:
            pass

    def release_all(self) -> None:
        for uid in list(self.held):
            self.release(uid)
