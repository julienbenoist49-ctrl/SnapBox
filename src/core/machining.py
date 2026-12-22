"""Usinage non destructif (anti-TNP) : perçages, trous normalisés, lamages/fraisages, empreintes.

Chaque opération est décrite par sa géométrie intrinsèque dans le repère local de la pièce
(origine sur la surface + sens de perçage + axe x + paramètres), jamais par un index de face.
Le solide usiné est toujours recalculé en rejouant les opérations depuis le solide vierge.
"""
from __future__ import annotations

import hashlib
import json
import math
import uuid
from dataclasses import dataclass, field
from typing import Any

from OCP.TopoDS import TopoDS_Shape

from . import crashlog
from . import geometry as geo
from . import transform as tf
from .component import CutoutFeature

OVERSHOOT = 0.5  # dépassement des outils de coupe (évite les faces coplanaires tangentes)


@dataclass
class MachiningOp:
    kind: str = "hole"  # "hole" | "cutout"
    label: str = ""
    origin: tf.Vec = (0.0, 0.0, 0.0)
    direction: tf.Vec = (0.0, 0.0, -1.0)  # sens de pénétration dans la matière
    xdir: tf.Vec = (1.0, 0.0, 0.0)
    diameter: float = 3.4
    depth: float | None = None  # None = débouchant
    counterbore_diameter: float = 0.0
    counterbore_depth: float = 0.0
    countersink_diameter: float = 0.0
    countersink_angle: float = 90.0
    thread: str = ""  # ex. "M3" : pré-trou de taraudage
    features: list[CutoutFeature] = field(default_factory=list)
    clearance: float = 0.0
    linked_instance: str | None = None
    auto: bool = False  # percée d'office à la pose : suit son composant, change de paroi avec lui, part avec lui
    enabled: bool = True
    params: dict[str, Any] = field(default_factory=dict)  # réglages de l'atelier (ré-édition), sans effet géométrique
    id: str = field(default_factory=lambda: "op_" + uuid.uuid4().hex[:8])

    # ---------------------------------------------------------------- sérialisation
    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "origin": [round(v, 9) for v in self.origin],
            "direction": [round(v, 9) for v in self.direction],
            "xdir": [round(v, 9) for v in self.xdir],
            "depth": self.depth,
            "enabled": self.enabled,
        }
        if self.kind == "hole":
            d.update(
                diameter=self.diameter,
                counterbore_diameter=self.counterbore_diameter,
                counterbore_depth=self.counterbore_depth,
                countersink_diameter=self.countersink_diameter,
                countersink_angle=self.countersink_angle,
                thread=self.thread,
            )
        else:
            d.update(features=[f.to_dict() for f in self.features], clearance=self.clearance)
        if self.linked_instance:
            d["linked_instance"] = self.linked_instance
        if self.auto:
            d["auto"] = True  # ignorée par les versions antérieures : l'empreinte y reste une découpe associée ordinaire
        if self.params:
            d["params"] = dict(self.params)
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "MachiningOp":
        return cls(
            id=d.get("id") or "op_" + uuid.uuid4().hex[:8],
            kind=d.get("kind", "hole"),
            label=d.get("label", ""),
            origin=tf.vec(d.get("origin", (0, 0, 0))),
            direction=tf.normalize(tf.vec(d.get("direction", (0, 0, -1)))),
            xdir=tf.normalize(tf.vec(d.get("xdir", (1, 0, 0)))),
            diameter=float(d.get("diameter", 3.4)),
            depth=None if d.get("depth") in (None, "") else float(d["depth"]),
            counterbore_diameter=float(d.get("counterbore_diameter", 0.0)),
            counterbore_depth=float(d.get("counterbore_depth", 0.0)),
            countersink_diameter=float(d.get("countersink_diameter", 0.0)),
            countersink_angle=float(d.get("countersink_angle", 90.0)),
            thread=d.get("thread", ""),
            features=[CutoutFeature.from_dict(f) for f in d.get("features", [])],
            clearance=float(d.get("clearance", 0.0)),
            linked_instance=d.get("linked_instance"),
            auto=bool(d.get("auto", False)),
            enabled=bool(d.get("enabled", True)),
            params=dict(d.get("params") or {}),
        )

    def copy(self, new_id: bool = False) -> "MachiningOp":
        op = MachiningOp.from_dict(self.to_dict())
        if new_id:
            op.id = "op_" + uuid.uuid4().hex[:8]
        return op

    def describe(self) -> str:
        if self.label:
            return self.label
        if self.kind == "hole":
            txt = f"Taraudage {self.thread}" if self.thread else f"Perçage Ø{self.diameter:g}"
            if self.counterbore_diameter:
                txt += f" lamé Ø{self.counterbore_diameter:g}"
            if self.countersink_diameter:
                txt += f" fraisé Ø{self.countersink_diameter:g}"
            txt += " débouchant" if self.depth is None else f" prof. {self.depth:g}"
            return txt
        feats = ", ".join(f.describe() for f in self.features) or "vide"
        return f"Empreinte ({feats}) jeu {self.clearance:g}"

    def frame(self) -> tf.Mat:
        return tf.from_frame(self.origin, self.xdir, self.direction)


# ------------------------------------------------------------------ outils de coupe
def _tool_frame(op: MachiningOp) -> tf.Mat:
    start = tf.sub(op.origin, tf.scale(tf.normalize(op.direction), OVERSHOOT))
    return tf.from_frame(start, op.xdir, op.direction)


def build_tools(op: MachiningOp, through_length: float) -> list[TopoDS_Shape]:
    """Solides outils (repère local de la pièce) pour une opération."""
    frame = _tool_frame(op)
    start = tf.get_translation(frame)
    direction = tf.axis_z(frame)
    length = (through_length + 2 * OVERSHOOT) if op.depth is None else (op.depth + OVERSHOOT)
    tools: list[TopoDS_Shape] = []
    if op.kind == "hole":
        if op.diameter <= 0:
            raise geo.GeometryError("diamètre de perçage invalide")
        tools.append(geo.cylinder(op.diameter / 2.0, length, start, direction))
        if op.counterbore_diameter > op.diameter and op.counterbore_depth > 0:
            tools.append(geo.cylinder(op.counterbore_diameter / 2.0, op.counterbore_depth + OVERSHOOT, start, direction))
        if op.countersink_diameter > op.diameter:
            half = math.radians(op.countersink_angle / 2.0)
            depth_cs = (op.countersink_diameter - op.diameter) / 2.0 / math.tan(half)
            r_top = op.countersink_diameter / 2.0 + OVERSHOOT * math.tan(half)
            tools.append(geo.cone(r_top, op.diameter / 2.0, depth_cs + OVERSHOOT, start, direction))
    elif op.kind == "cutout":
        c = max(0.0, op.clearance)
        for f in op.features:
            local = tf.chain(frame, tf.translation(f.x, f.y, 0.0))
            if f.shape == "circle":
                face = geo.circle_face(f.diameter + 2 * c, local)
            elif f.shape == "obround":
                face = geo.obround_face(f.width + 2 * c, f.height + 2 * c, local)
            elif f.shape == "polygon" and len(f.points) >= 3:
                face = geo.path_face(f.points, local, c) if c > 0 else geo.polygon_face(f.points, local)
            elif f.shape == "path" and len(f.points) >= 2:
                face = geo.path_face(f.points, local, c)
            else:
                face = geo.rect_face(f.width + 2 * c, f.height + 2 * c, f.corner_radius + (c if f.corner_radius > 0 else 0.0), local)
            tools.append(geo.prism(face, tf.scale(direction, length)))
    else:
        raise geo.GeometryError(f"opération inconnue : {op.kind}")
    return tools


def through_length_for(shape: TopoDS_Shape) -> float:
    b = geo.bounds(shape, False)
    size = geo.bounds_size(b)
    return math.sqrt(size[0] ** 2 + size[1] ** 2 + size[2] ** 2) * 2.0 + 10.0


def apply_ops(base: TopoDS_Shape, ops: list[MachiningOp]) -> tuple[TopoDS_Shape, list[str]]:
    """Rejoue les opérations actives depuis le solide vierge. Retourne (solide, erreurs)."""
    shape, errors, _fmap = apply_ops_with_history(base, ops)
    return shape, errors


def apply_ops_with_history(base: TopoDS_Shape, ops: list[MachiningOp]) -> tuple[TopoDS_Shape, list[str], dict[int, int]]:
    """Comme :func:`apply_ops` avec la correspondance faces usinées -> faces d'origine."""
    result, errors = machine(base, ops)
    return result.shape, errors, result.face_map


def machine(base: TopoDS_Shape, ops: list[MachiningOp]) -> tuple[geo.CutResult, list[str]]:
    """Rejoue les opérations actives ; seuls les corps rencontrés par les outils sont recalculés."""
    active = [op for op in ops if op.enabled]
    identity = {i: i for i in range(geo.count(base, "face"))}
    blank = geo.CutResult(base, identity, identity, [])
    if not active:
        return blank, []
    errors: list[str] = []
    through = through_length_for(base)
    tools: list[TopoDS_Shape] = []
    for op in active:
        try:
            tools.extend(build_tools(op, through))
        except Exception as exc:  # opération invalide : on la saute sans casser la pièce
            errors.append(f"{op.describe()} : {exc}")
    if not tools:
        return blank, errors
    try:
        result = geo.cut_bodies(base, tools)
        if geo.count(result.shape, "face") == 0:
            raise geo.GeometryError("l'usinage supprime toute la matière de la pièce")
    except Exception as exc:  # la pièce reste affichée non usinée, l'erreur est signalée dans l'arbre
        crashlog.log_exception("Usinage", exc)
        errors.append(str(exc))
        return blank, errors
    return result, errors


def ops_signature(ops: list[MachiningOp]) -> str:
    active = [op.to_dict() for op in ops if op.enabled]
    if not active:
        return ""
    for d in active:
        d.pop("label", None)
        d.pop("id", None)
        d.pop("params", None)
        for f in d.get("features", ()):
            f.pop("tolerance", None)
    blob = json.dumps(active, sort_keys=True).encode("utf-8")
    return hashlib.sha1(blob).hexdigest()[:16]


def hole_op(origin, direction, xdir=(1.0, 0.0, 0.0), diameter: float = 3.4, depth: float | None = None, **kwargs) -> MachiningOp:
    x, _y, z = tf.orthonormal_frame(direction, xdir)
    return MachiningOp(kind="hole", origin=tf.vec(origin), direction=z, xdir=x, diameter=diameter, depth=depth, **kwargs)


def cutout_op(origin, direction, xdir, features: list[CutoutFeature], clearance: float = 0.0, **kwargs) -> MachiningOp:
    x, _y, z = tf.orthonormal_frame(direction, xdir)
    return MachiningOp(kind="cutout", origin=tf.vec(origin), direction=z, xdir=x, features=list(features), clearance=clearance, **kwargs)
