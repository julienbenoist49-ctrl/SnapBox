"""Nomenclature (BOM) agrégée : composants, pièces générées et visserie, export CSV."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

COLUMNS = [
    "Repère", "Quantité", "Désignation", "Référence", "Catégorie", "Fabricant", "Fournisseur", "Réf. fournisseur", "URL",
    "Matière", "Source",
]


@dataclass
class BomRow:
    quantity: int
    designation: str
    reference: str
    category: str
    manufacturer: str
    supplier: str
    supplier_ref: str
    url: str
    material: str  # pièces générées et visserie (inox, laiton…) : la matière d'un composant de bibliothèque n'est plus saisie
    source: str


def bom_rows(document, visible_only: bool = True) -> list[BomRow]:
    asm = document.assembly
    prov = document.provider
    rows: dict[tuple, BomRow] = {}
    for p in asm.parts():
        if visible_only and not asm.is_visible(p.id):
            continue
        info = prov.info(p)
        designation = info.name or p.name
        material = info.material if p.source.kind != "library" or p.material_override else ""
        key = (designation, info.reference, info.manufacturer, info.supplier, info.supplier_ref, material, info.source_label)
        row = rows.get(key)
        if row is None:
            rows[key] = BomRow(1, designation, info.reference, info.category, info.manufacturer, info.supplier,
                               info.supplier_ref, info.url, material, info.source_label)
        else:
            row.quantity += 1
    order = {"Bibliothèque": 0, "Importée": 1, "Générée": 2, "Visserie": 3}
    return sorted(rows.values(), key=lambda r: (order.get(r.source, 9), r.category.lower(), r.designation.lower()))


def export_bom_csv(document, path: Path | str, delimiter: str = ";") -> Path:
    path = Path(path)
    rows = bom_rows(document)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh, delimiter=delimiter)
        w.writerow(COLUMNS)
        for i, r in enumerate(rows, start=1):
            w.writerow([
                i, r.quantity, r.designation, r.reference, r.category, r.manufacturer, r.supplier, r.supplier_ref, r.url,
                r.material, r.source,
            ])
    return path
