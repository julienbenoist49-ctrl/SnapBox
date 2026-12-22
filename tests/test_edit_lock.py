"""Verrous d'édition entre collègues sur une bibliothèque partagée."""
from __future__ import annotations

import json
import os
import time

import pytest

from src.core import edit_lock as el
from src.core.library import Library, LockedError

from conftest import find_uid


def _colleague(lib, uid, computer="PC-ATELIER", user="martin", pid=4242, age=0.0):
    """Verrou posé par un autre poste (fichier écrit comme le ferait son SnapBox)."""
    path = lib.locks.directory / f"{uid}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"user": user, "computer": computer, "pid": pid, "since": "2026-12-22T14:32:00",
                                "name": "x"}), encoding="utf-8")
    if age:
        t = time.time() - age
        os.utime(path, (t, t))
    return path


def test_own_lock_is_transparent_and_released(library):
    uid = find_uid(library, "RJ45")
    assert library.locks.acquire(uid, "RJ45") is None
    path = library.locks.directory / f"{uid}.lock"
    assert path.exists() and library.locks.other(uid) is None, "mon propre verrou ne me bloque pas"
    d = library.definition(uid).copy(); d.description = "modifié"
    library.update_definition(d, keep_thumbnail=True)
    library.locks.release(uid)
    assert not path.exists()
    assert not any(p.suffix == ".scmp" for p in library.locks.directory.iterdir())
    library.refresh(); assert library.definition(uid).description == "modifié"


def test_colleague_lock_blocks_edit_properties_and_delete(library):
    uid = find_uid(library, "RJ45")
    _colleague(library, uid)
    busy = library.locks.acquire(uid, "RJ45")
    assert busy is not None and busy.user == "martin" and busy.computer == "PC-ATELIER"
    msg = busy.message("Connecteur RJ45 panneau")
    assert "« Connecteur RJ45 panneau » est en cours de modification par martin (poste PC-ATELIER) depuis 14:32" in msg
    d = library.definition(uid).copy(); d.description = "écrasé"
    with pytest.raises(LockedError, match="en cours de modification par martin"):
        library.update_definition(d, keep_thumbnail=True)
    with pytest.raises(LockedError):
        library.delete(uid)
    assert library.definition(uid).description != "écrasé" and uid in library
    # les autres composants restent libres
    other = find_uid(library, "Entretoise")
    assert library.locks.acquire(other) is None
    library.locks.release(other)


def test_second_snapbox_on_same_library_sees_the_lock(library):
    """Deux bibliothèques ouvertes sur le même dossier (deux postes) : le premier qui ouvre l'éditeur garde la main."""
    uid = find_uid(library, "RJ45")
    other = Library(library.directory); other.refresh()
    assert library.locks.acquire(uid) is None
    other.locks.held.clear()
    lock = other.locks.holder(uid)
    assert lock is not None and lock.mine(), "même processus : c'est le mien"
    library.locks.release(uid)
    assert other.locks.holder(uid) is None


def test_stale_locks_are_taken_over(library, monkeypatch):
    uid = find_uid(library, "RJ45")
    _colleague(library, uid, age=el.STALE_SECONDS + 30)  # poste planté ou réseau coupé : plus de signe de vie
    assert library.locks.other(uid) is None and library.locks.acquire(uid) is None
    library.locks.release(uid)
    # même poste, processus disparu : périmé tout de suite
    _colleague(library, uid, computer=el._computer(), user=el._user(), pid=999_999_999)
    assert library.locks.other(uid) is None
    # signe de vie : un verrou rafraîchi ne périme pas
    _colleague(library, uid, age=el.STALE_SECONDS - 60)
    assert library.locks.other(uid) is not None


def test_heartbeat_and_release_never_removes_a_colleague_lock(library):
    uid = find_uid(library, "RJ45")
    assert library.locks.acquire(uid) is None
    path = library.locks.directory / f"{uid}.lock"
    old = time.time() - 120
    os.utime(path, (old, old))
    library.locks.touch(uid)
    assert time.time() - path.stat().st_mtime < 5
    _colleague(library, uid)  # repris par un collègue après péremption
    library.locks.release(uid)
    assert path.exists(), "le verrou du collègue reste"


def test_read_only_or_unwritable_library_has_no_lock(library, tmp_path):
    uid = find_uid(library, "RJ45")
    ro = Library(library.directory, read_only=True); ro.refresh()
    assert ro.locks.acquire(uid) is None and not ro.locks.directory.exists()
    _colleague(library, uid)
    assert ro.locks.holder(uid) is None, "lecture seule : personne n'écrit, rien à signaler"
    broken = library.locks.directory / "illisible.lock"
    broken.write_text("{pas du json", encoding="utf-8")
    assert library.locks.holder("illisible") is None, "un verrou abîmé ne bloque personne"
