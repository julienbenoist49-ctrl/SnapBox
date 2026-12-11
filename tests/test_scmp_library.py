"""Composant compilé .scmp (ZIP versionné) et bibliothèque partageable (écriture atomique, lecture seule)."""
from __future__ import annotations

import json
import zipfile

import pytest

from src.core import geometry as geo
from src.core.component import Anchor, ComponentDefinition, CutoutFeature, CutoutProfile, KeepOutZone
from src.core.library import Library, ReadOnlyLibraryError
from src.core.scmp import GEOMETRY, MANIFEST, THUMBNAIL, read_manifest, read_scmp, read_thumbnail, write_scmp

from conftest import find_uid


def _definition() -> ComponentDefinition:
    return ComponentDefinition(
        name="Bornier test", reference="BT-01", category="Connectique", manufacturer="ACME", supplier="Fournisseur",
        url="https://example.com/bt01", material="Plastique noir mat", density=1.4,
        face_colors={0: (1.0, 0.0, 0.0, 1.0)},
        anchors=[Anchor("Appui", (0, 0, 0), (0, 0, -1), (1, 0, 0), "mount")],
        cutout=CutoutProfile((0, 0, 0), (0, 0, -1), (1, 0, 0), [CutoutFeature("rect", 0, 0, 8, 6)]),
        keepout=KeepOutZone((-5, -5, -20), (5, 5, 0), "Câbles"),
        tags=["test"],
    )


def test_scmp_roundtrip(tmp_path):
    d = _definition()
    shape = geo.box(10, 8, 6, (-5, -4, 0))
    path = write_scmp(tmp_path / "bt.scmp", d, shape, b"\x89PNG fake")
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        assert {MANIFEST, GEOMETRY, THUMBNAIL} <= names
        manifest = json.loads(z.read(MANIFEST))
    assert manifest["schema_version"] == 1
    assert manifest["component_uuid"] == d.uuid
    d2, shape2 = read_scmp(path)
    assert d2.name == "Bornier test" and d2.reference == "BT-01" and d2.url == "https://example.com/bt01"
    assert d2.face_colors[0] == pytest.approx((1.0, 0.0, 0.0, 1.0))
    assert d2.anchors[0].normal == pytest.approx((0, 0, -1))
    assert d2.cutout.features[0].width == 8
    assert d2.keepout.label == "Câbles"
    assert d2.bbox == pytest.approx((-5, -4, 0, 5, 4, 6), abs=1e-3)
    assert geo.volume_and_centroid(shape2)[0] == pytest.approx(480.0)
    assert read_thumbnail(path) == b"\x89PNG fake"
    assert read_manifest(path).uuid == d.uuid
    assert not list(tmp_path.glob("*.tmp"))


def test_scmp_migration_unversioned_manifest(tmp_path):
    d = _definition()
    path = write_scmp(tmp_path / "old.scmp", d, geo.box(1, 1, 1))
    with zipfile.ZipFile(path) as z:
        files = {n: z.read(n) for n in z.namelist()}
    manifest = json.loads(files[MANIFEST])
    manifest.pop("schema_version")
    files[MANIFEST] = json.dumps(manifest).encode()
    with zipfile.ZipFile(path, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)
    assert read_manifest(path).name == d.name


def test_samples_generated(sample_library):
    names = {e.definition.name for e in sample_library.entries()}
    assert "Connecteur RJ45 panneau" in names
    assert "Entretoise M3x10" in names
    assert any("Carte contrôleur" in n for n in names)
    for e in sample_library.entries():
        assert e.definition.anchors
        assert sample_library.thumbnail(e.uuid)


def test_library_search_and_categories(library):
    assert find_uid(library, "rj45")
    assert library.search("Démo SnapBox")
    assert "Connectique" in library.categories()
    assert library.search("", "Connectique")
    assert not library.search("zzz-introuvable")


def test_library_save_edit_delete(library):
    d = _definition()
    path = library.save(d, geo.box(10, 8, 6))
    assert path.exists() and path.parent == library.directory
    library.refresh()
    assert d.uuid in library
    rev = library.definition(d.uuid).revision
    edited = library.definition(d.uuid).copy()
    edited.name = "Bornier modifié"
    library.update_definition(edited)
    library.refresh()
    assert library.definition(d.uuid).name == "Bornier modifié"
    assert library.definition(d.uuid).revision == rev + 1
    library.delete(d.uuid)
    library.refresh()
    assert d.uuid not in library and not path.exists()


def test_refresh_detects_colleague_changes(library):
    other = Library(library.directory)
    other.refresh()
    d = _definition()
    library.save(d, geo.box(1, 2, 3))
    changed = other.refresh()
    assert d.uuid in changed and d.uuid in other


def test_read_only_library(library):
    ro = Library(library.directory, read_only=True)
    ro.refresh()
    with pytest.raises(ReadOnlyLibraryError):
        ro.save(_definition(), geo.box(1, 1, 1))
    with pytest.raises(ReadOnlyLibraryError):
        ro.delete(next(iter(ro.entries())).uuid)


def test_corrupt_file_is_reported_not_fatal(library):
    (library.directory / "casse.scmp").write_bytes(b"pas un zip")
    library.refresh()
    assert library.errors and "casse.scmp" in library.errors[0]
    assert len(library) >= 4


def test_from_settings_fallback(tmp_path):
    from src.core.settings import Settings

    lib = Library.from_settings(Settings(library_path=str(tmp_path / "absent")))
    assert lib.fallback_message
