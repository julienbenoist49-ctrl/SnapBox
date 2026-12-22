"""Définition d'un composant de bibliothèque (``manifest.json`` du ``.scmp``, ``schema_version`` = 1)."""
from __future__ import annotations

import datetime as _dt
import re
import uuid as _uuid
from dataclasses import dataclass, field, replace
from typing import Any

from . import transform as tf
from .bodies import SubBody
from .materials import DEFAULT_COLOR, RGBA, normalize_rgba

SCHEMA_VERSION = 1

#: comportement d'accroche du mode Snap & Slide (champ ``mount_behavior`` du manifeste)
MOUNT_BEHAVIORS: dict[str, str] = {
    "surface_2d": "Sur paroi (2D)",
    "rail_1d": "Sur rail DIN (1D)",
    "rack_slot": "Dans baie / rack 19\"",
    "free": "Libre",
}
DEFAULT_MOUNT = "surface_2d"

#: règles d'accroche cumulables (champ ``mount_rules``, v0.5), appelées « modes de pose » dans l'interface (v0.7) ;
#: ``mount_behavior`` reste écrit pour les versions antérieures
MOUNT_RULES: dict[str, str] = {
    "face": "Plaquage sur face (2D)",
    "holes": "Aimantation trous / perçages",
    "edges": "Aimantation arêtes & bords",
    "rail": "Glissement rail DIN 35 mm (1D)",
    "rack": "Glissière baie 19\" (crans U)",
}
_BEHAVIOR_RULES = {"surface_2d": ("face", "holes"), "rail_1d": ("rail",), "rack_slot": ("rack",), "free": ()}

#: types d'ancre, appelées « points d'ancrage » dans l'interface (v0.7) ; ``hole`` et ``rail`` (v0.5) sont lus comme des
#: ancres ordinaires par les versions antérieures
ANCHOR_KINDS: dict[str, str] = {
    "mount": "Plaquage (montage)",
    "hole": "Trou (perçage, vissage)",
    "rail": "Clip rail DIN 35 mm",
    "axis": "Axe (vissage / insertion)",
    "custom": "Personnalisé",
}


def mount_behavior(value) -> str:
    """Valeur connue, sinon le comportement par défaut (manifestes anciens ou écrits par une version plus récente)."""
    return value if value in MOUNT_BEHAVIORS else DEFAULT_MOUNT


def rules_for_behavior(behavior) -> list[str]:
    """Règles équivalentes à un ancien ``mount_behavior`` : une paroi aimante aussi les trous (mode G par défaut)."""
    return list(_BEHAVIOR_RULES[mount_behavior(behavior)])


def normalize_rules(rules) -> list[str]:
    """Règles connues, sans doublon, dans l'ordre de :data:`MOUNT_RULES` (les inconnues d'une version future sont ignorées)."""
    given = {str(r) for r in rules or ()}
    return [r for r in MOUNT_RULES if r in given]


def behavior_for_rules(rules) -> str:
    """Comportement principal, pour les versions qui ne lisent que ``mount_behavior``."""
    r = set(rules or ())
    if "rack" in r:
        return "rack_slot"
    if "rail" in r:
        return "rail_1d"
    if r & {"face", "edges"}:
        return "surface_2d"
    return "free"


def clean_properties(value) -> dict[str, str]:
    """Propriétés personnalisées : noms non vides et uniques (casse ignorée), valeurs en texte, ordre conservé."""
    out: dict[str, str] = {}
    seen: set[str] = set()
    items = value.items() if isinstance(value, dict) else (value or [])
    for item in items:
        try:
            name, val = item
        except (TypeError, ValueError):
            continue
        name = " ".join(str(name).split())
        if not name or name.lower() in seen:
            continue
        seen.add(name.lower())
        out[name] = "" if val is None else str(val).strip()
    return out


_DEVIATION = r"[-+]?\s*\d+(?:[.,]\d+)?"
_SYMMETRIC = re.compile(rf"^(?:±|\+\s*/?\s*-)\s*(\d+(?:[.,]\d+)?)$")
_PAIR = re.compile(rf"^({_DEVIATION})\s*(?:/|;|\s)\s*({_DEVIATION})$")
_ISO_FIT = re.compile(r"^[A-Za-z]{1,2}\d{1,2}$")


def parse_tolerance(text) -> tuple[float, float] | None:
    """Écarts ``(inférieur, supérieur)`` en mm d'une tolérance saisie : « ±0,1 », « +0,2/0 », « 0/-0,1 ». ``None`` si elle
    est vide, illisible, ou donnée par une classe ISO (« H11 »), qui dépend du diamètre."""
    t = " ".join(str(text or "").replace("−", "-").replace("mm", " ").split())
    m = _SYMMETRIC.match(t)
    if m:
        v = float(m.group(1).replace(",", "."))
        return (-v, v)
    m = _PAIR.match(t)
    if m:
        a, b = (float(g.replace(" ", "").replace(",", ".")) for g in m.groups())
        return (min(a, b), max(a, b))
    return None


def valid_tolerance(text) -> bool:
    """Vide, écarts chiffrés, ou classe ISO (« H11 »)."""
    t = str(text or "").strip()
    return not t or parse_tolerance(t) is not None or bool(_ISO_FIT.match(t))


def clean_tolerance(text) -> str:
    """Écriture unique des écarts chiffrés (« +0.2 / 0 » → « +0,2/0 ») ; toute autre saisie est gardée telle quelle."""
    gap = parse_tolerance(text)
    if gap is None:
        return str(text or "").strip()
    lo, hi = gap
    if lo == -hi and hi > 0:
        return f"±{hi:g}".replace(".", ",")
    return "/".join(f"{v:+g}" if v else "0" for v in (hi, lo)).replace(".", ",")


def now_iso() -> str:
    return _dt.datetime.now().replace(microsecond=0).isoformat()


def new_uuid() -> str:
    return str(_uuid.uuid4())


def _v(value, default=(0.0, 0.0, 0.0)) -> tf.Vec:
    if value is None:
        return tuple(default)
    return tf.vec(value)


# ---------------------------------------------------------------------- ancres
@dataclass
class Anchor:
    """Point d'aimantation : origine, normale extérieure de la surface d'appui, axe x."""

    name: str = "Appui"
    origin: tf.Vec = (0.0, 0.0, 0.0)
    normal: tf.Vec = (0.0, 0.0, -1.0)
    xdir: tf.Vec = (1.0, 0.0, 0.0)
    kind: str = "mount"  # voir ANCHOR_KINDS : plaquage, trou, clip rail DIN, axe, personnalisée
    diameter: float = 0.0  # trou : Ø en mm (0 = inconnu)

    def frame(self) -> tf.Mat:
        return tf.from_frame(self.origin, self.xdir, self.normal)

    def moved(self, m: tf.Mat) -> "Anchor":
        """Même ancre après la transformation ``m`` (recalage du composant)."""
        return replace(self, origin=tf.apply_point(m, self.origin), normal=tf.normalize(tf.apply_vector(m, self.normal)),
                       xdir=tf.normalize(tf.apply_vector(m, self.xdir)))

    def to_dict(self) -> dict[str, Any]:
        d = {
            "name": self.name,
            "origin": list(self.origin),
            "normal": list(self.normal),
            "xdir": list(self.xdir),
            "kind": self.kind,
        }
        if self.diameter > 0.0:
            d["diameter"] = self.diameter
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Anchor":
        return cls(
            name=d.get("name", "Appui"),
            origin=_v(d.get("origin")),
            normal=tf.normalize(_v(d.get("normal"), (0, 0, -1))),
            xdir=tf.normalize(_v(d.get("xdir"), (1, 0, 0))),
            kind=d.get("kind", "mount"),
            diameter=float(d.get("diameter", 0.0) or 0.0),
        )


# ---------------------------------------------------------------------- empreinte
@dataclass
class CutoutFeature:
    """Élément 2D d'une empreinte dans le plan de découpe (coordonnées x, y en mm)."""

    shape: str = "rect"  # "rect" | "circle" | "obround" | "polygon" | "path" (segments et arcs)
    x: float = 0.0
    y: float = 0.0
    width: float = 10.0
    height: float = 10.0
    diameter: float = 10.0
    corner_radius: float = 0.0
    points: list[tuple[float, ...]] = field(default_factory=list)  # (x, y), ou (x, y, bombement) pour "path"
    tolerance: str = ""  # tolérance du constructeur (« +0,2/0 », « ±0,1 », « H11 ») : information, sans effet sur la découpe

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"shape": self.shape, "x": self.x, "y": self.y}
        if self.tolerance:
            d["tolerance"] = self.tolerance  # clé ignorée par les versions antérieures
        if self.shape in ("rect", "obround"):
            d.update(width=self.width, height=self.height, corner_radius=self.corner_radius)
        elif self.shape == "circle":
            d.update(diameter=self.diameter)
        elif self.shape in ("polygon", "path"):
            d.update(points=[list(p) for p in self.points])
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "CutoutFeature":
        return cls(
            shape=d.get("shape", "rect"),
            x=float(d.get("x", 0.0)),
            y=float(d.get("y", 0.0)),
            width=float(d.get("width", 10.0)),
            height=float(d.get("height", 10.0)),
            diameter=float(d.get("diameter", 10.0)),
            corner_radius=float(d.get("corner_radius", 0.0)),
            points=[tuple(float(c) for c in p) for p in d.get("points", [])],
            tolerance=str(d.get("tolerance") or ""),
        )

    def describe(self) -> str:
        if self.shape == "circle":
            text = f"Ø{self.diameter:g}"
        elif self.shape in ("rect", "obround"):
            text = f"{self.width:g}×{self.height:g}"
        elif self.shape == "path":
            text = f"contour {len(self.points)} segments"
        else:
            text = f"polygone {len(self.points)} pts"
        return f"{text} {self.tolerance}" if self.tolerance else text


@dataclass
class CutoutProfile:
    """Contour d'empreinte : plan de découpe (repère local du composant) + éléments 2D."""

    origin: tf.Vec = (0.0, 0.0, 0.0)
    normal: tf.Vec = (0.0, 0.0, -1.0)  # sens de pénétration dans la paroi support
    xdir: tf.Vec = (1.0, 0.0, 0.0)
    features: list[CutoutFeature] = field(default_factory=list)
    auto: bool = False  # v0.8 : percée d'office dans la paroi support dès la pose (``Document.sync_auto_drills``)

    def frame(self) -> tf.Mat:
        return tf.from_frame(self.origin, self.xdir, self.normal)

    def to_dict(self) -> dict[str, Any]:
        d = {
            "origin": list(self.origin),
            "normal": list(self.normal),
            "xdir": list(self.xdir),
            "features": [f.to_dict() for f in self.features],
        }
        if self.auto:
            d["auto"] = True  # clé ignorée par les versions antérieures (schema_version 1 inchangé)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "CutoutProfile | None":
        if not d:
            return None
        return cls(
            origin=_v(d.get("origin")),
            normal=tf.normalize(_v(d.get("normal"), (0, 0, -1))),
            xdir=tf.normalize(_v(d.get("xdir"), (1, 0, 0))),
            features=[CutoutFeature.from_dict(f) for f in d.get("features", [])],
            auto=bool(d.get("auto", False)),
        )


# ---------------------------------------------------------------------- dégagement
@dataclass
class KeepOutZone:
    """Volume de réserve (boîte dans le repère local du composant)."""

    min: tf.Vec = (-10.0, -10.0, -30.0)
    max: tf.Vec = (10.0, 10.0, 0.0)
    label: str = "Dégagement"

    def bounds(self) -> tuple[float, ...]:
        return (*self.min, *self.max)

    def to_dict(self) -> dict[str, Any]:
        return {"min": list(self.min), "max": list(self.max), "label": self.label}

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> "KeepOutZone | None":
        if not d:
            return None
        lo, hi = _v(d.get("min")), _v(d.get("max"))
        lo2 = tuple(min(a, b) for a, b in zip(lo, hi))
        hi2 = tuple(max(a, b) for a, b in zip(lo, hi))
        return cls(lo2, hi2, d.get("label", "Dégagement"))


# ---------------------------------------------------------------------- définition
@dataclass
class ComponentDefinition:
    uuid: str = field(default_factory=new_uuid)
    name: str = "Composant"
    reference: str = ""
    category: str = "Divers"
    manufacturer: str = ""
    supplier: str = ""
    url: str = ""
    description: str = ""
    material: str = ""  # matière et densité : plus saisies depuis la v0.9, relues et réécrites pour les anciennes versions
    density: float = 1.0
    body_color: RGBA = DEFAULT_COLOR
    face_colors: dict[int, RGBA] = field(default_factory=dict)
    anchors: list[Anchor] = field(default_factory=list)
    cutout: CutoutProfile | None = None
    keepout: KeepOutZone | None = None
    bbox: tuple[float, ...] = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    revision: int = 1
    created: str = field(default_factory=now_iso)
    modified: str = field(default_factory=now_iso)
    source_file: str = ""
    tags: list[str] = field(default_factory=list)
    bodies: list[SubBody] = field(default_factory=list)  # arborescence interne d'un STEP composé
    volume: float = 0.0  # mm³, calculé à la compilation (masse affichée sans relire le B-Rep)
    centroid: tf.Vec = (0.0, 0.0, 0.0)
    mount_rules: list[str] = field(default_factory=lambda: rules_for_behavior(DEFAULT_MOUNT))  # Snap & Slide, cumulables
    properties: dict[str, str] = field(default_factory=dict)  # propriétés personnalisées (ex. tension bobine), dans l'ordre
    subcategory: str = ""  # v0.9 : dossier à l'intérieur de la catégorie (« Douille-4mm » dans « Connecteur-Test »)
    supplier_ref: str = ""  # v0.9 : référence chez le fournisseur

    @property
    def mount_behavior(self) -> str:
        """Comportement principal (paroi 2D, rail DIN 1D, baie 19" ou libre), déduit des règles."""
        return behavior_for_rules(self.mount_rules)

    @mount_behavior.setter
    def mount_behavior(self, value: str) -> None:
        self.mount_rules = rules_for_behavior(value)

    @property
    def dimensions(self) -> tf.Vec:
        b = self.bbox
        return (b[3] - b[0], b[4] - b[1], b[5] - b[2])

    def face_color(self, index: int) -> RGBA:
        return self.face_colors.get(index, self.body_color)

    def to_manifest(self) -> dict[str, Any]:
        extra = {k: v for k, v in (("subcategory", self.subcategory), ("supplier_ref", self.supplier_ref)) if v}
        return {
            "schema_version": SCHEMA_VERSION,
            "format": "snapbox.component",
            "component_uuid": self.uuid,
            "name": self.name,
            "reference": self.reference,
            "category": self.category,
            "manufacturer": self.manufacturer,
            "supplier": self.supplier,
            "url": self.url,
            "description": self.description,
            "material": self.material,
            "density_g_cm3": self.density,
            "colors": {
                "body": list(self.body_color),
                "faces": {str(k): list(v) for k, v in sorted(self.face_colors.items())},
            },
            "anchors": [a.to_dict() for a in self.anchors],
            "mount_behavior": self.mount_behavior,
            "mount_rules": normalize_rules(self.mount_rules),
            "bodies": [b.to_dict() for b in self.bodies],
            "cutout": self.cutout.to_dict() if self.cutout else None,
            "keepout": self.keepout.to_dict() if self.keepout else None,
            "bbox_mm": list(self.bbox),
            "dimensions_mm": list(self.dimensions),
            "volume_mm3": self.volume,
            "centroid_mm": list(self.centroid),
            "revision": self.revision,
            "created": self.created,
            "modified": self.modified,
            "source_file": self.source_file,
            "tags": list(self.tags),
            # clé ignorée par les versions antérieures : le composant reste lisible (schema_version 1)
            "properties": clean_properties(self.properties),
            **extra,  # v0.9 : idem, et seulement si elles sont renseignées
            "files": {"geometry": "geometry.brep", "thumbnail": "thumbnail.png"},
        }

    @classmethod
    def from_manifest(cls, data: dict[str, Any]) -> "ComponentDefinition":
        data = migrate_manifest(dict(data))
        colors = data.get("colors", {}) or {}
        faces = {int(k): normalize_rgba(v) for k, v in (colors.get("faces") or {}).items()}
        return cls(
            uuid=data.get("component_uuid") or new_uuid(),
            name=data.get("name", "Composant"),
            reference=data.get("reference", ""),
            category=data.get("category", "Divers"),
            manufacturer=data.get("manufacturer", ""),
            supplier=data.get("supplier", ""),
            url=data.get("url", ""),
            description=data.get("description", ""),
            material=data.get("material", ""),
            density=float(data.get("density_g_cm3", 1.0)),
            body_color=normalize_rgba(colors.get("body", DEFAULT_COLOR)),
            face_colors=faces,
            anchors=[Anchor.from_dict(a) for a in data.get("anchors", [])],
            cutout=CutoutProfile.from_dict(data.get("cutout")),
            keepout=KeepOutZone.from_dict(data.get("keepout")),
            bbox=tuple(float(v) for v in data.get("bbox_mm", (0, 0, 0, 0, 0, 0))),
            revision=int(data.get("revision", 1)),
            created=data.get("created", now_iso()),
            modified=data.get("modified", now_iso()),
            source_file=data.get("source_file", ""),
            tags=list(data.get("tags", [])),
            bodies=[SubBody.from_dict(b) for b in data.get("bodies") or []],
            volume=float(data.get("volume_mm3", 0.0)),
            centroid=_v(data.get("centroid_mm")),
            mount_rules=(normalize_rules(data["mount_rules"]) if isinstance(data.get("mount_rules"), list)
                         else rules_for_behavior(data.get("mount_behavior"))),
            properties=clean_properties(data.get("properties")),
            subcategory=str(data.get("subcategory") or "").strip(),
            supplier_ref=str(data.get("supplier_ref") or "").strip(),
        )

    def copy(self) -> "ComponentDefinition":
        return ComponentDefinition.from_manifest(self.to_manifest())


# ---------------------------------------------------------------------- migrations
def _migrate_0_to_1(d: dict[str, Any]) -> dict[str, Any]:
    """Version 0 (prototype) : ``uuid``/``color``/``density`` à plat."""
    d["schema_version"] = 1
    if "component_uuid" not in d and "uuid" in d:
        d["component_uuid"] = d.pop("uuid")
    if "colors" not in d:
        d["colors"] = {"body": d.pop("color", list(DEFAULT_COLOR)), "faces": d.pop("face_colors", {})}
    if "density" in d and "density_g_cm3" not in d:
        d["density_g_cm3"] = d.pop("density")
    if "bbox" in d and "bbox_mm" not in d:
        d["bbox_mm"] = d.pop("bbox")
    return d


MIGRATIONS = {0: _migrate_0_to_1}


def migrate_manifest(d: dict[str, Any]) -> dict[str, Any]:
    version = int(d.get("schema_version", 0))
    while version < SCHEMA_VERSION:
        d = MIGRATIONS[version](d)
        version = int(d.get("schema_version", version + 1))
    return d
