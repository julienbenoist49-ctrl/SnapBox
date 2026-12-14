"""Recompiler ne doit jamais toucher à ce que l'utilisateur a mis dans ``dist/SnapBox``, ni casser un SnapBox ouvert."""
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("build_portable", Path(__file__).resolve().parents[1] / "build" / "build_portable.py")
bp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bp)

USER = ("lib/Exemple_1.scmp", "lib/Client_2.scmp", "settings.json", "autosave/p.autosave.sasm", "model.stp", "Projets/armoire.sasm",
        "assets/palettes/perso.json")


def _write(root, names, text):
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text + name, encoding="utf-8")


def _content(root):
    return {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8") for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def versions(tmp_path):
    target, new = tmp_path / "SnapBox", tmp_path / "nouveau" / "SnapBox"
    _write(target, ("SnapBox.exe", "_internal/a.dll", "_internal/perimee.dll", "LISEZMOI.md", "assets/x.json"), "ancien ")
    _write(target, USER, "utilisateur ")
    _write(new, ("SnapBox.exe", "_internal/a.dll", "LISEZMOI.md", "assets/x.json", "lib/Exemple_neuf.scmp"), "nouveau ")
    return new, target


def test_install_replaces_only_the_program(versions):
    new, target = versions
    assert bp.install(new, target) and not new.exists()
    assert _content(target) == {**{n: "utilisateur " + n for n in USER},
                                **{n: "nouveau " + n for n in ("SnapBox.exe", "_internal/a.dll", "LISEZMOI.md", "assets/x.json")}}


def test_first_install_brings_the_samples(versions):
    new, target = versions
    bp.shutil.rmtree(target)
    assert bp.install(new, target) and (target / "lib/Exemple_neuf.scmp").is_file()


@pytest.mark.skipif(sys.platform != "win32", reason="verrouillage des fichiers ouverts propre à Windows")
def test_running_snapbox_is_left_untouched(versions):
    """Vrai programme lancé depuis le dossier : Windows laisserait renommer son exécutable, il faut donc le détecter avant."""
    new, target = versions
    exe = target / "SnapBox.exe"
    shutil.copy2(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe", exe)
    size, before = exe.stat().st_size, sorted(p.relative_to(target) for p in target.rglob("*"))
    assert not bp.is_running(target)
    proc = subprocess.Popen([str(exe), "/k"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
    try:
        assert proc.poll() is None and bp.is_running(target)
        assert not bp.install(new, target)
        assert sorted(p.relative_to(target) for p in target.rglob("*")) == before and exe.stat().st_size == size
        assert (new / "SnapBox.exe").is_file()
    finally:
        proc.terminate()
        proc.wait(10)
    assert bp.install(new, target), "la version prête s'installe une fois l'application fermée"
    assert exe.read_text(encoding="utf-8") == "nouveau SnapBox.exe"


@pytest.mark.skipif(sys.platform != "win32", reason="verrouillage des fichiers ouverts propre à Windows")
@pytest.mark.parametrize("held", ["_internal/a.dll", "LISEZMOI.md"])
def test_locked_file_rolls_everything_back(versions, held):
    new, target = versions
    before, waiting = _content(target), _content(new)
    with open(target / held, "rb"):
        assert not bp.install(new, target)
        assert _content(target) == before and _content(new) == waiting
    assert bp.install(new, target), "la version prête s'installe une fois l'application fermée"
