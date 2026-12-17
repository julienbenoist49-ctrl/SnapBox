"""Vue Liste de la bibliothèque (sans Qt) : colonnes disponibles, valeurs affichées, tri et filtres par colonne.

Les colonnes de base décrivent le composant ; chaque propriété personnalisée en usage dans la bibliothèque (« Tension
bobine », « Courant de contact »…) devient une colonne ``prop:<nom>``. Un filtre de colonne cherche le texte, ou compare
un nombre : ``>10``, ``<=24``, ``=5``.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from .component import MOUNT_RULES, ComponentDefinition


@dataclass(frozen=True)
class Column:
    key: str
    title: str
    numeric: bool = False


PROP_PREFIX = "prop:"
BASE_COLUMNS: tuple[Column, ...] = (
    Column("name", "Nom"),
    Column("reference", "Référence"),
    Column("category", "Catégorie"),
    Column("manufacturer", "Fabricant"),
    Column("supplier", "Fournisseur"),
    Column("dimensions", "Dimensions (mm)", True),
    Column("mass", "Masse (g)", True),
    Column("material", "Matériau"),
    Column("mount", "Modes de pose"),
    Column("description", "Description"),
    Column("url", "URL"),
    Column("revision", "Révision", True),
    Column("modified", "Modifié le"),
    Column("file", "Fichier"),
)
DEFAULT_COLUMNS = ("name", "reference", "category", "manufacturer", "supplier", "dimensions")
_NUMBER = re.compile(r"[-+]?\d+(?:[.,]\d+)?")
_COMPARE = re.compile(r"^\s*(<=|>=|<|>|=)\s*([-+]?\d+(?:[.,]\d+)?)")


def fold(text: str) -> str:
    """Minuscules sans accents, pour chercher « resistance » dans « Résistance »."""
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()


def leading_number(text: str) -> float | None:
    """Premier nombre d'un texte : « 24 V DC » → 24.0, « 10,5 A » → 10.5."""
    m = _NUMBER.search(text or "")
    return float(m.group(0).replace(",", ".")) if m else None


def property_column(name: str, numeric: bool = False) -> Column:
    return Column(PROP_PREFIX + name, name, numeric)


def available_columns(library) -> list[Column]:
    """Colonnes de base, puis une colonne par propriété personnalisée en usage (numérique si toutes ses valeurs le sont)."""
    cols = list(BASE_COLUMNS)
    entries = library.entries()
    for name in library.property_names():
        values = [e.definition.properties.get(name, "") for e in entries]
        values = [v for v in values if v.strip()]
        cols.append(property_column(name, bool(values) and all(leading_number(v) is not None for v in values)))
    return cols


def _dims(d: ComponentDefinition) -> tuple[float, float, float]:
    b = d.bbox
    return (b[3] - b[0], b[4] - b[1], b[5] - b[2]) if len(b) == 6 else (0.0, 0.0, 0.0)


def cell_text(entry, key: str) -> str:
    """Texte affiché dans la cellule ``key`` de la ligne d'un composant."""
    d: ComponentDefinition = entry.definition
    if key.startswith(PROP_PREFIX):
        return d.properties.get(key[len(PROP_PREFIX):], "")
    if key == "dimensions":
        x, y, z = _dims(d)
        return f"{x:.1f} × {y:.1f} × {z:.1f}" if x or y or z else ""
    if key == "mass":
        return f"{d.volume * d.density / 1000.0:.1f}" if d.volume else ""
    if key == "mount":
        return ", ".join(MOUNT_RULES[r] for r in d.mount_rules if r in MOUNT_RULES) or "Libre"
    if key == "revision":
        return f"r{d.revision}"
    if key == "modified":
        return d.modified[:16].replace("T", " ")
    if key == "file":
        return entry.path.name
    return str(getattr(d, key, "") or "")


def numeric_value(entry, key: str) -> float | None:
    d: ComponentDefinition = entry.definition
    if key == "dimensions":
        x, y, z = _dims(d)
        return x * y * z  # encombrement : du plus petit au plus gros
    if key == "mass":
        return d.volume * d.density / 1000.0 if d.volume else None
    if key == "revision":
        return float(d.revision)
    return leading_number(cell_text(entry, key))


def sort_key(entry, column: Column) -> tuple:
    """Clé de tri : les nombres avant le texte, cellules vides en dernier."""
    text = cell_text(entry, column.key)
    if column.numeric:
        n = numeric_value(entry, column.key)
        return (0, n, "") if n is not None else (1, 0.0, fold(text))
    return (0 if text else 1, 0.0, fold(text))


def _compare(value: float | None, op: str, ref: float) -> bool:
    if value is None:
        return False
    return {"<": value < ref, ">": value > ref, "<=": value <= ref, ">=": value >= ref, "=": abs(value - ref) < 1e-9}[op]


def matches_filter(entry, key: str, text: str) -> bool:
    """Filtre d'une colonne : texte contenu (accents et casse ignorés), ou comparaison ``>10``, ``<=24``, ``=5``."""
    text = (text or "").strip()
    if not text:
        return True
    m = _COMPARE.match(text)
    if m:
        return _compare(numeric_value(entry, key), m.group(1), float(m.group(2).replace(",", ".")))
    return all(w in fold(cell_text(entry, key)) for w in fold(text).split())


def matches(entry, words: str, filters: dict[str, str]) -> bool:
    """Recherche globale (tous les mots, dans toutes les métadonnées et propriétés) et filtres de colonnes."""
    d: ComponentDefinition = entry.definition
    hay = fold(" ".join([d.name, d.reference, d.category, d.manufacturer, d.supplier, d.description, " ".join(d.tags),
                         " ".join(f"{k} {v}" for k, v in d.properties.items())]))
    if not all(w in hay for w in fold(words).split()):
        return False
    return all(matches_filter(entry, k, t) for k, t in filters.items())
