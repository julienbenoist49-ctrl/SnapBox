"""Association portable des fichiers (.sasm, .sasmz, .scmp) : registre en mémoire, jamais le vrai registre."""
from __future__ import annotations

from pathlib import Path

from src.core import file_assoc as fa
from src.core.settings import Settings

EXE = Path(r"E:\SnapBox-0.5.0\SnapBox.exe")


def test_first_launch_registers_everything():
    reg = fa.MemoryRegistry()
    assert fa.needs_update(reg, EXE, "0.5.0") == [".sasm", ".sasmz", ".scmp"]
    fa.register(reg, EXE, "0.5.0")
    assert reg.get(r"Software\Classes\.sasm") == "SnapBox.Project"
    assert reg.get(r"Software\Classes\SnapBox.Project\shell\open\command") == f'"{EXE}" "%1"'
    assert reg.get(r"Software\Classes\SnapBox.Component\DefaultIcon") == f'"{EXE}",0'
    assert all(b.ours and fa._same(b.exe, EXE) and b.version == "0.5.0" for b in fa.inspect(reg))
    assert fa.needs_update(reg, EXE, "0.5.0", exists=lambda p: True) == []
    assert "associé à ce SnapBox" in fa.describe(reg, EXE)


def test_moved_folder_and_versions_never_ping_pong():
    reg = fa.MemoryRegistry()
    old = Path(r"D:\SnapBox-0.4.0\SnapBox.exe")
    fa.register(reg, old, "0.4.0")
    assert fa.needs_update(reg, EXE, "0.5.0", exists=lambda p: True) == [".sasm", ".sasmz", ".scmp"], "une version plus ancienne cède"
    assert fa.needs_update(reg, EXE, "0.5.0", exists=lambda p: False), "dossier déplacé ou clé retirée : repris"
    fa.register(reg, EXE, "0.5.0")
    assert fa.needs_update(reg, old, "0.4.0", exists=lambda p: True) == [], "l'ancienne copie relancée ne reprend rien"
    twin = Path(r"F:\copie\SnapBox.exe")
    assert fa.needs_update(reg, twin, "0.5.0", exists=lambda p: True) == [], "même version ailleurs : la première garde"
    assert fa.needs_update(reg, EXE, "0.5.1", exists=lambda p: True) == [".sasm", ".sasmz", ".scmp"], "même dossier, mise à jour"


def test_foreign_application_is_kept_until_the_button():
    reg = fa.MemoryRegistry()
    reg.set(r"Software\Classes\.scmp", "", "AutreLogiciel.Fichier")
    reg.set(r"Software\Classes\AutreLogiciel.Fichier\shell\open\command", "", r'"C:\Autre\autre.exe" "%1"')
    assert fa.needs_update(reg, EXE, "0.5.0") == [".sasm", ".sasmz"]
    assert "autre application" in fa.describe(reg, EXE)
    fa.register(reg, EXE, "0.5.0")  # bouton « Associer les fichiers à SnapBox »
    assert reg.get(r"Software\Classes\.scmp") == "SnapBox.Component"


def test_startup_check_respects_the_option_and_never_raises():
    reg = fa.MemoryRegistry()
    s = Settings()
    s.check_file_associations = False
    assert fa.check_at_startup(s, "0.5.0", reg, EXE) is None and not reg.values
    s.check_file_associations = True
    msg = fa.check_at_startup(s, "0.5.0", reg, EXE)
    assert msg and ".sasm" in msg and reg.get(r"Software\Classes\.sasmz") == "SnapBox.PackAndGo"
    assert fa.check_at_startup(s, "0.5.0", reg, EXE) is None, "déjà associé à ce SnapBox : rien à faire"

    class Broken(fa.MemoryRegistry):
        def set(self, *a):
            raise PermissionError("refusé")

    assert fa.check_at_startup(s, "0.5.0", Broken(), EXE) is None, "un registre refusé n'empêche jamais le démarrage"
    assert fa.check_at_startup(s, "0.5.0", None, None) is None, "lancé depuis Python : aucune association"


def test_settings_round_trip():
    s = Settings.from_dict({"schema_version": 1, "check_file_associations": False})
    assert s.check_file_associations is False and Settings().check_file_associations is True
    assert Settings.from_dict(s.to_dict()).check_file_associations is False
