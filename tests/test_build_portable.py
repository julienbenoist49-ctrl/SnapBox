"""Une version publiée n'est jamais écrasée, et les données de l'utilisateur passent de version en version sans être touchées."""
import importlib.util
import os
import shutil
import subprocess
import sys
import zipfile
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


# ---------------------------------------------------------------------- versions numérotées
def _age(root, hours):
    for p in root.rglob("*"):
        if p.is_file():
            os.utime(p, (1_800_000_000 - hours * 3600,) * 2)


@pytest.fixture
def dist(tmp_path):
    """Anciens dossiers sans numéro, une version numérotée plus ancienne et une version jamais ouverte."""
    d = tmp_path / "dist"
    _write(d / "SnapBox", ("SnapBox.exe", "settings.json", "lib/vieux.scmp", "model.stp"), "0.1 ")
    _write(d / "nouveau/SnapBox", ("SnapBox.exe", "settings.json", "lib/client.scmp", "lib/shapes/trou.sshp", "autosave/p.sasm",
                                   "assets/palettes/perso.json", "assets/palettes/base.json"), "0.2 ")
    _write(d / "SnapBox-0.2.5", ("SnapBox.exe", "lib/exemple.scmp"), "neuf ")
    _age(d / "SnapBox", 10), _age(d / "nouveau", 2), _age(d / "SnapBox-0.2.5", 0)
    _write(d / ".fabrication/SnapBox", ("SnapBox.exe", "_internal/a.dll", "lib/exemple.scmp", "assets/palettes/base.json"), "0.3 ")
    return d


def test_new_version_gets_its_own_folder_with_the_latest_user_data(dist):
    others = {n: _content(dist / n) for n in ("SnapBox", "nouveau", "SnapBox-0.2.5")}
    assert bp.find_user_data(dist) == dist / "nouveau" / "SnapBox", "dossier utilisé en dernier ; une version jamais ouverte ne compte pas"
    target = bp.publish(dist / ".fabrication/SnapBox", dist, "0.3.0")
    assert target == dist / "SnapBox-0.3.0"
    assert _content(target) == {
        "SnapBox.exe": "0.3 SnapBox.exe", "_internal/a.dll": "0.3 _internal/a.dll", "assets/palettes/base.json": "0.3 assets/palettes/base.json",
        "settings.json": "0.2 settings.json", "lib/client.scmp": "0.2 lib/client.scmp", "lib/shapes/trou.sshp": "0.2 lib/shapes/trou.sshp",
        "autosave/p.sasm": "0.2 autosave/p.sasm", "assets/palettes/perso.json": "0.2 assets/palettes/perso.json"}
    assert {n: _content(dist / n) for n in others} == others, "les versions précédentes restent intactes"


def test_published_version_is_never_overwritten(dist):
    bp.publish(dist / ".fabrication/SnapBox", dist, "0.3.0")
    with pytest.raises(SystemExit, match="APP_VERSION"):
        bp.check_version(dist, "0.3.0", replace=False)
    bp.check_version(dist, "0.3.1", replace=False)
    _write(dist / ".fabrication/SnapBox", ("SnapBox.exe", "_internal/a.dll", "lib/exemple.scmp", "assets/palettes/base.json"), "refait ")
    with pytest.raises(SystemExit):
        bp.publish(dist / ".fabrication/SnapBox", dist, "0.3.0")
    _write(dist / "SnapBox-0.3.0", ("lib/client.scmp",), "modifié ")
    target = bp.publish(dist / ".fabrication/SnapBox", dist, "0.3.0", replace=True)
    after = _content(target)
    assert after["SnapBox.exe"] == "refait SnapBox.exe" and after["lib/client.scmp"] == "modifié lib/client.scmp" and "lib/exemple.scmp" not in after


def test_archive_is_named_after_the_version_and_holds_no_user_data(dist):
    path = bp.zip_path(dist, "0.3.0")
    bp.make_zip(dist / ".fabrication/SnapBox", path)
    assert path.name == "SnapBox-0.3.0-win64-portable.zip" and not list(dist.glob("*.tmp"))
    with zipfile.ZipFile(path) as z:
        assert sorted(z.namelist()) == ["SnapBox-0.3.0/SnapBox.exe", "SnapBox-0.3.0/_internal/a.dll",
                                        "SnapBox-0.3.0/assets/palettes/base.json", "SnapBox-0.3.0/lib/exemple.scmp"]
    with pytest.raises(SystemExit):
        bp.check_version(dist, "0.3.0", replace=False)


def test_first_version_ever_has_the_samples(tmp_path):
    new = tmp_path / ".fabrication/SnapBox"
    _write(new, ("SnapBox.exe", "lib/exemple.scmp"), "")
    assert bp.find_user_data(tmp_path) is None
    assert (bp.publish(new, tmp_path, "1.0.0") / "lib/exemple.scmp").is_file()
