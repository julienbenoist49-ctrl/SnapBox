"""Propriétés personnalisées des composants et vue Liste de la bibliothèque (colonnes, tri, filtres)."""
from __future__ import annotations

import pytest

from src.core import library_table as lt
from src.core.component import ComponentDefinition, clean_properties
from src.core.library import Library

from conftest import find_uid


def test_custom_properties_are_kept_in_the_manifest_and_old_files_still_read():
    d = ComponentDefinition(name="Relais", category="Relais")
    d.properties = {"Tension bobine": " 24 V DC ", "Courant de contact": "10 A", "": "x", "tension BOBINE": "doublon"}
    data = d.to_manifest()
    assert data["properties"] == {"Tension bobine": "24 V DC", "Courant de contact": "10 A"}, "noms vides et doublons écartés"
    back = ComponentDefinition.from_manifest(data)
    assert list(back.properties) == ["Tension bobine", "Courant de contact"], "ordre conservé"
    del data["properties"]
    assert ComponentDefinition.from_manifest(data).properties == {}, "composant d'une version antérieure"
    assert clean_properties([("A", 1), ("bad",), None]) == {"A": "1"}


def test_properties_are_saved_searchable_and_suggested_per_category(library: Library):
    uid = find_uid(library, "RJ45")
    thumb = library.thumbnail(uid)
    d = library.definition(uid).copy()
    d.properties = {"Catégorie IP": "IP20", "Courant max": "1,5 A"}
    library.update_definition(d, keep_thumbnail=True)
    assert library.thumbnail(uid) == thumb, "l'image n'est pas recalculée pour des propriétés"
    again = Library(library.directory)
    again.refresh()
    assert again.definition(uid).properties == {"Catégorie IP": "IP20", "Courant max": "1,5 A"}
    assert [e.uuid for e in again.search("ip20")] == [uid], "la recherche globale lit les propriétés"
    cat = again.definition(uid).category
    assert again.property_names(cat) == ["Catégorie IP", "Courant max"] and again.property_names("Autre catégorie") == []


def test_list_columns_sorting_and_column_filters(library: Library):
    uids = [e.uuid for e in library.entries()]
    for i, uid in enumerate(uids):
        d = library.definition(uid).copy()
        d.properties = {"Tension": f"{(i + 1) * 12} V"} if i < 3 else {}
        library.update_definition(d, keep_thumbnail=True)
    cols = {c.key: c for c in lt.available_columns(library)}
    assert [c.key for c in lt.BASE_COLUMNS][:6] == list(lt.DEFAULT_COLUMNS)
    tension = cols["prop:Tension"]
    assert tension.numeric and tension.title == "Tension", "toutes les valeurs sont des nombres"
    entries = library.entries()
    ordered = sorted(entries, key=lambda e: lt.sort_key(e, tension))
    assert [lt.cell_text(e, tension.key) for e in ordered] == ["12 V", "24 V", "36 V"] + [""] * (len(entries) - 3), "cases vides à la fin"
    assert [lt.cell_text(e, tension.key) for e in entries if lt.matches_filter(e, tension.key, ">=24")] in (["24 V", "36 V"], ["36 V", "24 V"])
    assert sum(lt.matches_filter(e, tension.key, "=12") for e in entries) == 1
    assert sum(lt.matches_filter(e, tension.key, "24") for e in entries) == 1, "texte : contenu"
    rj = library.get(find_uid(library, "RJ45"))
    assert lt.matches(rj, "rj45 connecteur", {}) and lt.matches(rj, "", {"name": "rj"}) and not lt.matches(rj, "", {"name": "relais"})
    assert lt.matches(rj, "", {"category": lt.cell_text(rj, "category").upper()}), "casse et accents ignorés"
    dims = lt.cell_text(rj, "dimensions")
    assert dims.count("×") == 2 and lt.numeric_value(rj, "dimensions") > 0
    assert lt.cell_text(rj, "revision").startswith("r") and lt.cell_text(rj, "file").endswith(".scmp")
    assert lt.leading_number("10,5 A") == pytest.approx(10.5) and lt.leading_number("—") is None
