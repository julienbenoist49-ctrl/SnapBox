"""MatLib : palette de matériaux (couleur, opacité, densité) chargée depuis ``assets/palettes``."""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .paths import get_palettes_dir

RGBA = tuple[float, float, float, float]

DEFAULT_COLOR: RGBA = (0.72, 0.74, 0.78, 1.0)
DEFAULT_DENSITY = 1.0


@dataclass(frozen=True)
class Material:
    name: str
    color: tuple[float, float, float]
    opacity: float = 1.0
    density: float = DEFAULT_DENSITY  # g/cm3
    metallic: float = 0.0
    roughness: float = 0.6
    category: str = ""

    @property
    def rgba(self) -> RGBA:
        return (self.color[0], self.color[1], self.color[2], self.opacity)


_FALLBACK = [
    Material("Aluminium brut", (0.78, 0.80, 0.82), 1.0, 2.70, 0.85, 0.45, "Métal"),
    Material("Inox A2", (0.70, 0.71, 0.73), 1.0, 7.93, 0.9, 0.35, "Métal"),
    Material("Plastique noir mat", (0.10, 0.10, 0.11), 1.0, 1.05, 0.0, 0.85, "Plastique"),
    Material("PCB vert FR4", (0.05, 0.42, 0.18), 1.0, 1.85, 0.0, 0.45, "Électronique"),
]


@lru_cache(maxsize=4)
def _load(path_str: str) -> tuple[Material, ...]:
    path = Path(path_str)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        out = []
        for m in data.get("materials", []):
            out.append(
                Material(
                    name=m["name"],
                    color=tuple(float(c) for c in m.get("color", DEFAULT_COLOR[:3]))[:3],
                    opacity=float(m.get("opacity", 1.0)),
                    density=float(m.get("density", DEFAULT_DENSITY)),
                    metallic=float(m.get("metallic", 0.0)),
                    roughness=float(m.get("roughness", 0.6)),
                    category=m.get("category", ""),
                )
            )
        return tuple(out) or tuple(_FALLBACK)
    except (OSError, ValueError, KeyError):
        return tuple(_FALLBACK)


def palette_path() -> Path:
    return get_palettes_dir() / "matlib_default.json"


def all_materials() -> list[Material]:
    return list(_load(str(palette_path())))


def get_material(name: str | None) -> Material | None:
    if not name:
        return None
    for m in all_materials():
        if m.name.lower() == str(name).lower():
            return m
    return None


def material_or_default(name: str | None) -> Material:
    return get_material(name) or Material(name or "Indéfini", DEFAULT_COLOR[:3], 1.0, DEFAULT_DENSITY)


def rgba_to_hex(rgba) -> str:
    r, g, b = (max(0, min(255, int(round(c * 255)))) for c in rgba[:3])
    return f"#{r:02X}{g:02X}{b:02X}"


def hex_to_rgba(text: str, alpha: float = 1.0) -> RGBA:
    t = text.lstrip("#")
    r, g, b = int(t[0:2], 16), int(t[2:4], 16), int(t[4:6], 16)
    a = int(t[6:8], 16) / 255.0 if len(t) >= 8 else alpha
    return (r / 255.0, g / 255.0, b / 255.0, a)


def normalize_rgba(value) -> RGBA:
    if value is None:
        return DEFAULT_COLOR
    if isinstance(value, str):
        return hex_to_rgba(value)
    vals = [float(v) for v in value]
    if any(v > 1.0 for v in vals[:3]):
        vals = [v / 255.0 for v in vals[:3]] + vals[3:]
    if len(vals) == 3:
        vals.append(1.0)
    return (vals[0], vals[1], vals[2], vals[3])
