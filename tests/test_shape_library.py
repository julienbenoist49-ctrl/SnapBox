"""Formes partagées ``.sshp`` : aller-retour, dossier réseau vivant, fichiers abîmés et lecture seule."""
from __future__ import annotations

import json
import os

import pytest

from src.core import profile2d as p2
from src.core.library import Library
from src.core.shape_library import ShapeError, SharedShape, read_shape_file
from src.core.standard_shapes import SHAPES


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "lib").mkdir()
    return tmp_path / "lib"


def shape(name="Embase C14", **kw):
    return SharedShape.from_contours(name, SHAPES["iec_c14"].contours(), (-5.0, 2.0), category="Alimentation", notes="vérifié", **kw)


def test_round_trip_keeps_everything(folder):
    lib = Library(folder)
    assert lib.shapes.shapes() == [] and not (folder / "shapes").exists()
    saved = lib.shapes.save(shape(reference="703W"))
    (path,) = (folder / "shapes").iterdir()
    assert path.suffix == ".sshp" and path.name.startswith("Embase_C14")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1 and data["units"] == "mm" and len(data["holes"]) == 2
    back = Library(folder).shapes.get(saved.uuid)
    assert back == read_shape_file(path) and back.name == "Embase C14" and back.reference == "703W" and back.created == back.modified != ""
    assert abs(p2.area(back.outline)) > max(abs(p2.area(h)) for h in back.holes), "le grand contour est le contour principal"
    x0, x1, y0, y1 = p2.bounds(back.placed())
    assert (x0 + x1) / 2 == pytest.approx(5.0) and (y0 + y1) / 2 == pytest.approx(-2.0), "point d'accroche à l'origine"
    for c, d in zip(back.contours(), shape().contours()):
        assert [v for pt in c for v in pt] == pytest.approx([v for pt in d for v in pt], abs=1e-6)


def test_first_save_in_an_empty_folder_is_listed_at_once(folder):
    """Le dictionnaire vide était confondu avec « jamais lu » : la première forme n'apparaissait qu'après Actualiser."""
    shapes = Library(folder).shapes
    assert shapes.shapes() == []
    saved = shapes.save(shape())
    assert shapes.named("EMBASE c14").uuid == saved.uuid and [s.name for s in shapes.shapes("alim c14")] == ["Embase C14"]


def test_colleagues_changes_appear_after_refresh(folder):
    mine, theirs = Library(folder).shapes, Library(folder).shapes
    assert mine.shapes() == []
    s = theirs.save(shape())
    assert mine.shapes() == [] and mine.refresh() and [x.uuid for x in mine.shapes()] == [s.uuid] and not mine.refresh()
    s.name = "Embase C14 large"
    theirs.save(s)
    os.utime(next((folder / "shapes").iterdir()), (2_000_000_000, 2_000_000_000))
    assert mine.refresh() and mine.get(s.uuid).name == "Embase C14 large" and len(list((folder / "shapes").iterdir())) == 1
    theirs.delete(s.uuid)
    assert mine.refresh() and mine.shapes() == []


def test_damaged_and_newer_files_do_not_hide_the_others(folder):
    lib = Library(folder).shapes
    lib.save(shape())
    (folder / "shapes" / "abime.sshp").write_text("{", encoding="utf-8")
    (folder / "shapes" / "futur.sshp").write_text(json.dumps({**shape().to_dict(), "schema_version": 2}), encoding="utf-8")
    (folder / "shapes" / "ouvert.sshp").write_text(json.dumps({**shape().to_dict(), "outline": [[0, 0, 0]]}), encoding="utf-8")
    lib.refresh()
    assert len(lib.shapes()) == 1 and len(lib.errors) == 3 and any("plus récente" in e for e in lib.errors)


def test_interrupted_write_leaves_the_previous_file(folder, monkeypatch):
    lib = Library(folder).shapes
    saved = lib.save(shape())
    path = next((folder / "shapes").iterdir())
    before = path.read_bytes()

    def broken(*_a, **_k):
        raise PermissionError("partage coupé")

    monkeypatch.setattr(os, "replace", broken)
    with pytest.raises(ShapeError, match="partage coupé"):
        lib.save(saved)
    assert path.read_bytes() == before


def test_read_only_library_refuses_changes(folder):
    uid = Library(folder).shapes.save(shape()).uuid
    locked = Library(folder, read_only=True).shapes
    assert locked.get(uid) is not None
    for action in (lambda: locked.save(shape("Autre")), lambda: locked.delete(uid)):
        with pytest.raises(ShapeError, match="lecture seule"):
            action()


def test_invalid_contours_are_refused():
    with pytest.raises(ShapeError):
        SharedShape.from_contours("vide", [])
