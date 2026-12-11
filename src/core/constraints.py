"""Relations de positionnement persistantes : aimantation (Mate Connector) et cotes aux bords.

- :class:`MateRelation` : plaquage de deux repères (origine + normale + axe x), retournement,
  rotation et décalage ; suit la pièce cible quand elle bouge ;
- :class:`SupportRelation` : pose sur une face plane avec cotes pilotantes ``du``/``dv`` par
  rapport aux bords de la face support (centre ou bord extérieur, bord de référence inversable).

Tous les repères sont stockés dans les repères locaux des pièces (anti-TNP).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable

from . import transform as tf

FLIP_MAT = tf.rot_x(180.0)

Extents = tuple[float, float, float, float]  # (a_umin, a_umax, a_vmin, a_vmax) de l'empreinte


def _frame_dict(o, n, x) -> dict[str, list[float]]:
    return {"origin": [round(v, 9) for v in o], "normal": [round(v, 9) for v in n], "xdir": [round(v, 9) for v in x]}


def _frame_from(d: dict[str, Any]) -> tuple[tf.Vec, tf.Vec, tf.Vec]:
    return tf.vec(d.get("origin", (0, 0, 0))), tf.normalize(tf.vec(d.get("normal", (0, 0, 1)))), tf.normalize(tf.vec(d.get("xdir", (1, 0, 0))))


@dataclass
class MateRelation:
    target: str
    target_origin: tf.Vec
    target_normal: tf.Vec
    target_xdir: tf.Vec
    moving_origin: tf.Vec
    moving_normal: tf.Vec
    moving_xdir: tf.Vec
    flip: bool = False
    angle: float = 0.0
    offset: float = 0.0
    label: str = "Aimantation"
    kind: str = field(default="mate", init=False)

    def target_frame(self) -> tf.Mat:
        return tf.from_frame(self.target_origin, self.target_xdir, self.target_normal)

    def moving_frame(self) -> tf.Mat:
        return tf.from_frame(self.moving_origin, self.moving_xdir, self.moving_normal)

    def seat(self) -> tf.Mat:
        return tf.chain(tf.translation(0.0, 0.0, self.offset), tf.rot_z(self.angle), tf.identity() if self.flip else FLIP_MAT)

    def world(self, target_world: tf.Mat, extents_fn: Callable[["MateRelation"], Extents] | None = None) -> tf.Mat:
        return tf.chain(target_world, self.target_frame(), self.seat(), tf.inverse(self.moving_frame()))

    def update_from_world(self, moving_world: tf.Mat, target_world: tf.Mat, extents_fn=None) -> bool:
        """Réinterprète un déplacement libre : rotation autour de la normale / décalage seulement."""
        rel = tf.chain(tf.inverse(self.target_frame()), tf.inverse(target_world), moving_world, self.moving_frame())
        o = tf.get_translation(rel)
        z = tf.axis_z(rel)
        expected = (0.0, 0.0, 1.0) if self.flip else (0.0, 0.0, -1.0)
        if tf.dot(z, expected) < 0.9999 or math.hypot(o[0], o[1]) > 1e-4:
            return False
        x = tf.axis_x(rel)
        self.angle = round(math.degrees(math.atan2(x[1], x[0])), 9)
        self.offset = o[2]
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "mate",
            "target": self.target,
            "target_frame": _frame_dict(self.target_origin, self.target_normal, self.target_xdir),
            "moving_frame": _frame_dict(self.moving_origin, self.moving_normal, self.moving_xdir),
            "flip": self.flip,
            "angle": self.angle,
            "offset": self.offset,
            "label": self.label,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "MateRelation":
        to, tn, tx = _frame_from(d.get("target_frame", {}))
        mo, mn, mx = _frame_from(d.get("moving_frame", {}))
        return cls(d["target"], to, tn, tx, mo, mn, mx, bool(d.get("flip", False)), float(d.get("angle", 0.0)),
                   float(d.get("offset", 0.0)), d.get("label", "Aimantation"))

    def describe(self) -> str:
        txt = self.label or "Aimantation"
        extra = []
        if self.flip:
            extra.append("inversée")
        if abs(self.angle) > 1e-6:
            extra.append(f"{self.angle:g}°")
        if abs(self.offset) > 1e-6:
            extra.append(f"décalage {self.offset:g} mm")
        return txt + (f" ({', '.join(extra)})" if extra else "")


@dataclass
class SupportRelation:
    target: str
    plane_origin: tf.Vec
    plane_normal: tf.Vec
    plane_u: tf.Vec
    bounds: tuple[float, float, float, float]  # (umin, umax, vmin, vmax) relatifs à plane_origin
    moving_origin: tf.Vec
    moving_normal: tf.Vec
    moving_xdir: tf.Vec
    du: float = 0.0
    dv: float = 0.0
    ref_u: str = "min"  # "min" = bord gauche, "max" = bord droit
    ref_v: str = "min"  # "min" = bord bas, "max" = bord haut
    mode_u: str = "center"  # "center" | "edge"
    mode_v: str = "center"
    angle: float = 0.0
    flip: bool = False
    offset: float = 0.0
    label: str = "Posé sur face"
    kind: str = field(default="support", init=False)

    # ---------------------------------------------------------------- repères
    @property
    def plane_v(self) -> tf.Vec:
        return tf.cross(self.plane_normal, self.plane_u)

    def moving_frame(self) -> tf.Mat:
        return tf.from_frame(self.moving_origin, self.moving_xdir, self.moving_normal)

    def seat_rotation(self) -> tf.Mat:
        return tf.chain(tf.rot_z(self.angle), tf.identity() if self.flip else FLIP_MAT)

    def footprint_matrix(self) -> tf.Mat:
        """Passage repère local de la pièce -> repère d'assise (plan, origine = ancre)."""
        return tf.chain(self.seat_rotation(), tf.inverse(self.moving_frame()))

    # ---------------------------------------------------------------- cotes
    def uv_from_dims(self, ext: Extents) -> tuple[float, float]:
        umin, umax, vmin, vmax = self.bounds
        a_umin, a_umax, a_vmin, a_vmax = ext
        if self.ref_u == "min":
            pu = umin + self.du - (a_umin if self.mode_u == "edge" else 0.0)
        else:
            pu = umax - self.du - (a_umax if self.mode_u == "edge" else 0.0)
        if self.ref_v == "min":
            pv = vmin + self.dv - (a_vmin if self.mode_v == "edge" else 0.0)
        else:
            pv = vmax - self.dv - (a_vmax if self.mode_v == "edge" else 0.0)
        return pu, pv

    def dims_from_uv(self, pu: float, pv: float, ext: Extents) -> tuple[float, float]:
        umin, umax, vmin, vmax = self.bounds
        a_umin, a_umax, a_vmin, a_vmax = ext
        if self.ref_u == "min":
            du = pu + (a_umin if self.mode_u == "edge" else 0.0) - umin
        else:
            du = umax - (pu + (a_umax if self.mode_u == "edge" else 0.0))
        if self.ref_v == "min":
            dv = pv + (a_vmin if self.mode_v == "edge" else 0.0) - vmin
        else:
            dv = vmax - (pv + (a_vmax if self.mode_v == "edge" else 0.0))
        return du, dv

    def set_reference(self, axis: str, ref: str | None = None, mode: str | None = None, ext: Extents | None = None) -> None:
        """Change bord de référence / mode sans déplacer la pièce (la cote est recalculée)."""
        ext = ext or (0.0, 0.0, 0.0, 0.0)
        pu, pv = self.uv_from_dims(ext)
        if axis == "u":
            if ref:
                self.ref_u = ref
            if mode:
                self.mode_u = mode
        else:
            if ref:
                self.ref_v = ref
            if mode:
                self.mode_v = mode
        self.du, self.dv = self.dims_from_uv(pu, pv, ext)

    def plane_frame_at(self, pu: float, pv: float) -> tf.Mat:
        o = tf.add(self.plane_origin, tf.add(tf.scale(self.plane_u, pu), tf.scale(self.plane_v, pv)))
        return tf.from_frame(o, self.plane_u, self.plane_normal)

    def world(self, target_world: tf.Mat, extents_fn: Callable[["SupportRelation"], Extents] | None = None) -> tf.Mat:
        ext = extents_fn(self) if extents_fn else (0.0, 0.0, 0.0, 0.0)
        pu, pv = self.uv_from_dims(ext)
        return tf.chain(target_world, self.plane_frame_at(pu, pv), tf.translation(0.0, 0.0, self.offset),
                        self.seat_rotation(), tf.inverse(self.moving_frame()))

    def update_from_world(self, moving_world: tf.Mat, target_world: tf.Mat, extents_fn=None) -> bool:
        """Glissement plan / rotation autour de la normale / décalage : met à jour les cotes."""
        base = tf.from_frame(self.plane_origin, self.plane_u, self.plane_normal)
        rel = tf.chain(tf.inverse(base), tf.inverse(target_world), moving_world, self.moving_frame())
        z = tf.axis_z(rel)
        expected = (0.0, 0.0, 1.0) if self.flip else (0.0, 0.0, -1.0)
        if tf.dot(z, expected) < 0.9999:
            return False
        o = tf.get_translation(rel)
        x = tf.axis_x(rel)
        self.angle = round(math.degrees(math.atan2(x[1], x[0])), 9)
        self.offset = o[2]
        ext = extents_fn(self) if extents_fn else (0.0, 0.0, 0.0, 0.0)
        self.du, self.dv = self.dims_from_uv(o[0], o[1], ext)
        return True

    def dimension_lines(self, target_world: tf.Mat, ext: Extents) -> list[dict[str, Any]]:
        """Géométrie des cotes aux bords (repère monde) pour la surimpression du viewport."""
        umin, umax, vmin, vmax = self.bounds
        a_umin, a_umax, a_vmin, a_vmax = ext
        pu, pv = self.uv_from_dims(ext)
        base = tf.chain(target_world, tf.from_frame(self.plane_origin, self.plane_u, self.plane_normal))
        lift = 0.05

        def w(u, v):
            return tf.apply_point(base, (u, v, lift))

        out = []
        mu = pu + (a_umin if self.ref_u == "min" else a_umax) if self.mode_u == "edge" else pu
        ru = umin if self.ref_u == "min" else umax
        out.append({"axis": "u", "value": self.du, "start": w(ru, pv), "end": w(mu, pv),
                    "edge_a": w(ru, vmin), "edge_b": w(ru, vmax)})
        mv = pv + (a_vmin if self.ref_v == "min" else a_vmax) if self.mode_v == "edge" else pv
        rv = vmin if self.ref_v == "min" else vmax
        out.append({"axis": "v", "value": self.dv, "start": w(pu, rv), "end": w(pu, mv),
                    "edge_a": w(umin, rv), "edge_b": w(umax, rv)})
        return out

    # ---------------------------------------------------------------- sérialisation
    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "support",
            "target": self.target,
            "plane": _frame_dict(self.plane_origin, self.plane_normal, self.plane_u),
            "bounds": [round(v, 9) for v in self.bounds],
            "moving_frame": _frame_dict(self.moving_origin, self.moving_normal, self.moving_xdir),
            "du": self.du,
            "dv": self.dv,
            "ref_u": self.ref_u,
            "ref_v": self.ref_v,
            "mode_u": self.mode_u,
            "mode_v": self.mode_v,
            "angle": self.angle,
            "flip": self.flip,
            "offset": self.offset,
            "label": self.label,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "SupportRelation":
        po, pn, pu = _frame_from(d.get("plane", {}))
        mo, mn, mx = _frame_from(d.get("moving_frame", {}))
        b = d.get("bounds", (0, 0, 0, 0))
        return cls(d["target"], po, pn, pu, tuple(float(v) for v in b), mo, mn, mx,
                   float(d.get("du", 0.0)), float(d.get("dv", 0.0)), d.get("ref_u", "min"), d.get("ref_v", "min"),
                   d.get("mode_u", "center"), d.get("mode_v", "center"), float(d.get("angle", 0.0)),
                   bool(d.get("flip", False)), float(d.get("offset", 0.0)), d.get("label", "Posé sur face"))

    def describe(self) -> str:
        ru = "gauche" if self.ref_u == "min" else "droite"
        rv = "bas" if self.ref_v == "min" else "haut"
        return f"{self.label} : {self.du:.2f} mm du bord {ru}, {self.dv:.2f} mm du bord {rv}"


Relation = MateRelation | SupportRelation


def relation_from_dict(d: dict[str, Any] | None) -> Relation | None:
    if not d:
        return None
    if d.get("kind") == "support":
        return SupportRelation.from_dict(d)
    if d.get("kind") == "mate":
        return MateRelation.from_dict(d)
    return None
