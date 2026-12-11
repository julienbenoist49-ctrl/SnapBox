"""Nomenclature (BOM) agrégée : composants, pièces générées et visserie, export CSV."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from pathlib import Path

COLUMNS = [
    "Repère", "Quantité", "Désignation", "Référence", "Catégorie", "Fabricant", "Fournisseur", "URL",
    "Matière", "Masse unitaire (g)", "Masse totale (g)", "Source",
]


@dataclass
class BomRow:
    quantity: int
    designation: str
    reference: str
    category: str
    manufacturer: str
    supplier: str
    url: str
    material: str
    unit_mass: float
    source: str

    @property
    def total_mass(self) -> float:
        return self.unit_mass * self.quantity


def bom_rows(document, visible_only: bool = True) -> list[BomRow]:
    asm = document.assembly
    prov = document.provider
    rows: dict[tuple, BomRow] = {}
    for p in asm.parts():
        if visible_only and not asm.is_visible(p.id):
            continue
        info = prov.info(p)
        designation = info.name or p.name
        key = (designation, info.reference, info.manufacturer, info.supplier, info.material, info.source_label)
        mass = prov.mass_grams(p)
        row = rows.get(key)
        if row is None:
            rows[key] = BomRow(1, designation, info.reference, info.category, info.manufacturer, info.supplier,
                               info.url, info.material, mass, info.source_label)
        else:
            # masse unitaire moyenne (pièces usinées différemment)
            row.unit_mass = (row.unit_mass * row.quantity + mass) / (row.quantity + 1)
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
                i, r.quantity, r.designation, r.reference, r.category, r.manufacturer, r.supplier, r.url, r.material,
                f"{r.unit_mass:.2f}".replace(".", ",") if delimiter == ";" else f"{r.unit_mass:.2f}",
                f"{r.total_mass:.2f}".replace(".", ",") if delimiter == ";" else f"{r.total_mass:.2f}",
                r.source,
            ])
    return path
