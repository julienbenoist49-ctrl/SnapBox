"""Bibliothèque v0.9 : sous-catégories, référence fournisseur, tolérances de perçage ; matière et densité ne sont plus saisies
mais restent lues et réécrites pour les versions antérieures."""
from __future__ import annotations

import pytest

from src.core import commands as C
from src.core import library_table as lt
from src.core.component import ComponentDefinition, CutoutFeature, clean_tolerance, parse_tolerance, valid_tolerance
from src.core.exporters.bom import bom_rows
from src.core.layout_tools import BomLine, match_lines
from src.core.library import Library
from src.core.machining import MachiningOp, ops_signature
from src.core.settings import Settings

from conftest import find_uid


@pytest.mark.parametrize("text, gap, clean", [
    ("+0,2/0", (0.0, 0.2), "+0,2/0"),
    ("+0.2 / 0", (0.0, 0.2), "+0,2/0"),
    ("0/-0,1", (-0.1, 0.0), "0/-0,1"),
    ("-0,1 +0,2", (-0.1, 0.2), "+0,2/-0,1"),
    ("±0,1", (-0.1, 0.1), "±0,1"),
    ("+/- 0.1 mm", (-0.1, 0.1), "±0,1"),
    ("H11", None, "H11"),
    ("", None, ""),
])
def test_tolerance_is_read_and_written_the_same_way(text, gap, clean):
    assert parse_tolerance(text) == gap and valid_tolerance(text) and clean_tolerance(text) == clean
    assert parse_tolerance(clean) == gap, "une tolérance relue garde ses écarts"


def test_unreadable_tolerance_is_kept_but_reported():
    assert not valid_tolerance("environ 0,2") and clean_tolerance(" environ 0,2 ") == "environ 0,2"


def test_new_fields_round_trip_and_stay_absent_when_empty():
    d = ComponentDefinition(name="Douille", category="Connecteur-Test", material="Laiton", density=8.5)
    empty = d.to_manifest()
    assert "subcategory" not in empty and "supplier_ref" not in empty
    assert empty["material"] == "Laiton" and empty["density_g_cm3"] == 8.5, "clés gardées pour les versions antérieures"
    d.subcategory, d.supplier_ref = "Douille-4mm", "123-4567"
    back = ComponentDefinition.from_manifest(d.to_manifest())
    assert (back.subcategory, back.supplier_ref) == ("Douille-4mm", "123-4567")
    f = CutoutFeature("circle", diameter=12.2)
    assert "tolerance" not in f.to_dict() and f.describe() == "Ø12.2"
    f.tolerance = "+0,2/0"
    assert CutoutFeature.from_dict(f.to_dict()).tolerance == "+0,2/0" and f.describe() == "Ø12.2 +0,2/0"


def test_tolerance_never_changes_the_machined_geometry():
    op = MachiningOp("cutout", features=[CutoutFeature("circle", diameter=12.2)])
    before = ops_signature([op])
    op.features[0].tolerance = "H11"
    assert ops_signature([op]) == before and op.to_dict()["features"][0]["tolerance"] == "H11"


def test_subcategories_filter_search_and_columns(library):
    uid = find_uid(library, "RJ45")
    d = library.definition(uid).copy()
    d.subcategory, d.supplier_ref = "RJ45 panneau", "RS 123-4567"
    library.update_definition(d, keep_thumbnail=True)
    again = Library(library.directory)
    again.refresh()
    assert again.subcategories(d.category) == ["RJ45 panneau"] and again.subcategories("Visserie") == []
    assert [e.uuid for e in again.search("", d.category, "RJ45 panneau")] == [uid]
    assert again.search("", d.category, "Autre") == []
    assert uid in [e.uuid for e in again.search("123-4567")], "la recherche lit la référence fournisseur"
    e = again.get(uid)
    assert lt.cell_text(e, "subcategory") == "RJ45 panneau" and lt.cell_text(e, "supplier_ref") == "RS 123-4567"
    assert lt.matches(e, "123-4567", {}) and lt.matches(e, "", {"subcategory": "panneau"})
    assert not {"mass", "material"} & {c.key for c in lt.available_columns(again)}


def test_supplier_reference_reaches_bom_and_parts_lists(document):
    doc = document
    lib = doc.provider.library
    uid = find_uid(lib, "RJ45")
    d = lib.definition(uid).copy()
    d.supplier_ref = "123-4567"
    lib.update_definition(d, keep_thumbnail=True)
    doc.provider.invalidate_components({uid})
    doc.execute(C.InsertLibraryComponent(uid))
    row = next(r for r in bom_rows(doc) if r.reference == d.reference)
    assert row.supplier_ref == "123-4567" and row.material == "", "matière d'un composant de bibliothèque : plus saisie, plus affichée"
    ((_line, found),) = match_lines([BomLine("123 4567")], [e.definition for e in lib.entries()])
    assert found == uid, "« Implanter une liste » reconnaît aussi la référence du fournisseur"


def test_default_columns_follow_but_a_personal_choice_stays():
    old = {"schema_version": 1, "library_view": {"columns": ["name", "reference", "category", "manufacturer", "supplier", "dimensions"]}}
    assert Settings.from_dict(old).library_view.columns == list(lt.DEFAULT_COLUMNS)
    mine = {"schema_version": 1, "library_view": {"columns": ["name", "supplier", "mass"]}}
    assert Settings.from_dict(mine).library_view.columns == ["name", "supplier", "mass"], "colonne disparue ignorée à l'affichage"
