"""settings.json versionné, chemins relatifs à la racine applicative, bibliothèque réseau avec repli."""
from __future__ import annotations

import json
import os
from pathlib import Path

from src.core import paths
from src.core.settings import SCHEMA_VERSION, Settings, load_settings, migrate_settings, save_settings


def test_app_root_override(app_root):
    assert paths.get_app_root() == app_root.resolve()
    assert paths.get_settings_path() == app_root.resolve() / "settings.json"
    assert paths.get_default_library_dir() == app_root.resolve() / "lib"


def test_assets_resolved():
    assert (paths.get_palettes_dir() / "matlib_default.json").is_file()
    assert (paths.get_standards_dir() / "fasteners_iso.json").is_file()


def test_defaults_and_roundtrip(tmp_path):
    s = Settings()
    assert s.schema_version == SCHEMA_VERSION == 1
    assert s.library_path == "./lib"
    assert s.assembly.translate_steps == [0.5, 1.0, 5.0]
    assert s.assembly.rotate_steps == [15.0, 45.0, 90.0]
    assert s.fabrication.cutout_clearance == 0.2
    s.library_path = r"\\serveur\CAO\SnapBox_Lib"
    s.library_read_only = True
    s.assembly.translate_step = 5.0
    s.display.mouse_preset = "solidworks"
    s.fabrication.autosave_minutes = 7
    path = save_settings(s, tmp_path / "settings.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    s2 = load_settings(path)
    assert s2.library_path == r"\\serveur\CAO\SnapBox_Lib"
    assert s2.library_read_only is True
    assert s2.assembly.translate_step == 5.0
    assert s2.display.mouse_preset == "solidworks"
    assert s2.fabrication.autosave_minutes == 7
    assert not list(tmp_path.glob("*.tmp")), "écriture atomique : aucun fichier temporaire résiduel"


def test_migration_from_unversioned(tmp_path):
    legacy = {"library_path": "D:/lib", "gizmo": {"translate_step": 5.0}}
    migrated = migrate_settings(dict(legacy))
    assert migrated["schema_version"] == 1
    p = tmp_path / "settings.json"
    p.write_text(json.dumps(legacy), encoding="utf-8")
    s = load_settings(p)
    assert s.schema_version == 1
    assert s.library_path == "D:/lib"


def test_corrupt_settings_fall_back_to_defaults(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text("{ pas du json", encoding="utf-8")
    s = load_settings(p)
    assert s.library_path == "./lib"


def test_unknown_keys_are_ignored(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text(json.dumps({"schema_version": 1, "futur": 42, "display": {"background": "dark", "inconnu": 1}}), encoding="utf-8")
    s = load_settings(p)
    assert s.display.background == "dark"


def test_resolve_user_path(app_root):
    assert paths.resolve_user_path("./lib") == app_root.resolve() / "lib"
    assert paths.resolve_user_path("") == paths.get_default_library_dir()
    absolute = Path(os.path.abspath(os.sep)) / "x"
    assert paths.resolve_user_path(str(absolute)) == absolute


def test_network_detection():
    assert paths.is_unc_path(r"\\serveur\CAO\SnapBox_Lib")
    assert paths.is_unc_path("//serveur/partage")
    assert paths.is_network_path(r"\\serveur\CAO")
    assert not paths.is_unc_path(r"C:\Users")


def test_check_dir_access(tmp_path):
    ok = paths.check_dir_access(tmp_path)
    assert ok.ok and ok.writable
    missing = paths.check_dir_access(tmp_path / "absent")
    assert not missing.ok
    created = paths.check_dir_access(tmp_path / "nouveau", create=True)
    assert created.ok and (tmp_path / "nouveau").is_dir()


def test_library_location_custom_and_read_only(tmp_path):
    s = Settings(library_path=str(tmp_path))
    loc = paths.get_library_location(s)
    assert loc.path == tmp_path and not loc.is_fallback and not loc.read_only
    s.library_read_only = True
    assert paths.get_library_location(s).read_only


def test_library_location_fallback_when_share_unavailable(tmp_path):
    s = Settings(library_path=str(tmp_path / "partage_absent"))
    loc = paths.get_library_location(s)
    assert loc.is_fallback
    assert loc.path == paths.get_default_library_dir()
    assert "repli" in loc.message


def test_unc_unreachable_falls_back_quickly():
    import time

    s = Settings(library_path=r"\\snapbox-serveur-inexistant.invalid\CAO\Lib")
    t0 = time.perf_counter()
    loc = paths.get_library_location(s)
    assert loc.is_fallback
    assert time.perf_counter() - t0 < paths.NETWORK_TIMEOUT_S + 5.0
