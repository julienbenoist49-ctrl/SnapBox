"""Paramètres généraux de SnapBox (``settings.json`` versionné, ``schema_version`` = 1)."""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from .paths import get_settings_path

SCHEMA_VERSION = 1


@dataclass
class AssemblySettings:
    translate_steps: list[float] = field(default_factory=lambda: [0.5, 1.0, 5.0])
    translate_step: float = 1.0
    rotate_steps: list[float] = field(default_factory=lambda: [15.0, 45.0, 90.0])
    rotate_step: float = 15.0
    edge_dim_mode: str = "center"  # "center" | "edge"
    magnet_radius_px: int = 14
    snap_slide: bool = True  # Aimant auto (G, ex-Snap & Slide) : glissement guidé sur paroi, rail DIN ou baie
    slide_gap: float = 0.0  # jeu entre deux modules juxtaposés, mm
    rack_u_snap: bool = True  # crans de 1U (44,45 mm) dans une baie 19"
    snap_edges_first: bool = False  # Aimant auto : arêtes avant trous (comme Alt maintenue)
    live_dims: bool = True  # bouton Cotes : cotes X / Y / Z et écart au voisin pendant le glissement
    gizmo_rotation: bool = False  # Gizmo épuré : arcs de rotation seulement sur demande (R ou bouton « Rotation »)
    gizmo_planes: bool = False  # poignées planaires XY / XZ / YZ (Paramètres ▸ Assemblage)


@dataclass
class DisplaySettings:
    mouse_preset: str = "freecad"  # "freecad" | "solidworks" | "fusion" | "classic"
    invert_zoom: bool = False
    background: str = "gradient_light"  # "gradient_light" | "dark" | "studio_white"
    linear_deflection: float = 0.1
    angular_deflection: float = 0.5
    show_keepout: bool = True
    display_mode: str = "shaded_edges"  # "shaded_edges" | "shaded" | "wireframe" | "xray"
    render_backend: str = "auto"  # "auto" | "gpu" | "gpu_nomsaa" | "software"
    gl_fallback: str = ""  # repli décidé après un plantage du pilote OpenGL ("" = aucun)


@dataclass
class FabricationSettings:
    cutout_clearance: float = 0.2
    fastener_material: str = "Inox A2"
    plate_material: str = "Aluminium brut"
    autosave_minutes: int = 5
    undo_limit: int = 100
    hole_fit: str = "medium"  # ISO 273 : "fine" | "medium" | "coarse"
    bom_delimiter: str = ";"
    stl_deflection: float = 0.05


@dataclass
class LibraryViewSettings:
    """Fenêtre Bibliothèque : vignettes ou liste, colonnes affichées (dans l'ordre) et leurs largeurs."""

    mode: str = "grid"  # "grid" (vignettes) | "list" (tableau)
    columns: list[str] = field(default_factory=lambda: ["name", "reference", "category", "manufacturer", "supplier", "dimensions"])
    widths: dict[str, int] = field(default_factory=dict)


@dataclass
class LookupSettings:
    """Recherche d'une référence (« Récupérer métadonnées », « Vérifier obsolescence / disponibilité »), ouverte dans le
    navigateur : ni API, ni clé. ``custom_search`` : site personnel ajouté aux sites proposés, ``{ref}`` remplacé par la
    référence (ex. ``https://www.monfournisseur.fr/recherche?q={ref}``) ; vide = sites standard seulement."""

    custom_search: str = ""


@dataclass
class Settings:
    schema_version: int = SCHEMA_VERSION
    library_path: str = "./lib"
    library_read_only: bool = False
    projects_dir: str = ""
    exports_dir: str = ""
    check_file_associations: bool = True  # SnapBox.exe portable : .sasm / .sasmz / .scmp repris au démarrage si besoin
    assembly: AssemblySettings = field(default_factory=AssemblySettings)
    display: DisplaySettings = field(default_factory=DisplaySettings)
    fabrication: FabricationSettings = field(default_factory=FabricationSettings)
    library_view: LibraryViewSettings = field(default_factory=LibraryViewSettings)
    lookup: LookupSettings = field(default_factory=LookupSettings)
    recent_projects: list[str] = field(default_factory=list)
    window_state: dict[str, Any] = field(default_factory=dict)

    # ------------------------------------------------------------------ sérialisation
    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["schema_version"] = SCHEMA_VERSION
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Settings":
        data = migrate_settings(dict(data))
        s = cls()
        for f in fields(cls):
            if f.name not in data:
                continue
            value = data[f.name]
            current = getattr(s, f.name)
            if hasattr(current, "__dataclass_fields__") and isinstance(value, dict):
                setattr(s, f.name, _merge_dataclass(current, value))
            else:
                setattr(s, f.name, value)
        s.schema_version = SCHEMA_VERSION
        # « snapbox » était la valeur par défaut des versions de développement, jamais un choix explicite : elle
        # prend le nouveau profil par défaut ; l'ancien comportement reste disponible sous le nom « classic »
        if s.display.mouse_preset not in ("freecad", "solidworks", "fusion", "classic"):
            s.display.mouse_preset = "freecad"
        return s

    def add_recent(self, path: str, limit: int = 10) -> None:
        path = str(path)
        if path in self.recent_projects:
            self.recent_projects.remove(path)
        self.recent_projects.insert(0, path)
        del self.recent_projects[limit:]


def _merge_dataclass(instance, values: dict[str, Any]):
    known = {f.name: f for f in fields(instance)}
    for key, value in values.items():
        if key in known:
            default = getattr(instance, key)
            if isinstance(default, float) and isinstance(value, int):
                value = float(value)
            setattr(instance, key, value)
    return instance


# ---------------------------------------------------------------------- migrations
def _migrate_0_to_1(data: dict[str, Any]) -> dict[str, Any]:
    """Version 0 (fichier plat sans ``schema_version``) -> version 1 (sections)."""
    out: dict[str, Any] = {"schema_version": 1}
    out["library_path"] = data.pop("library_path", data.pop("library_dir", "./lib"))
    out["library_read_only"] = data.pop("library_read_only", False)
    for key in ("projects_dir", "exports_dir", "recent_projects", "window_state"):
        if key in data:
            out[key] = data.pop(key)
    for section in ("assembly", "display", "fabrication"):
        if isinstance(data.get(section), dict):
            out[section] = data.pop(section)
    # anciennes clés à plat
    flat_map = {
        "translate_step": ("assembly", "translate_step"),
        "rotate_step": ("assembly", "rotate_step"),
        "linear_deflection": ("display", "linear_deflection"),
        "cutout_clearance": ("fabrication", "cutout_clearance"),
        "autosave_minutes": ("fabrication", "autosave_minutes"),
    }
    for key, (section, name) in flat_map.items():
        if key in data:
            out.setdefault(section, {})[name] = data.pop(key)
    return out


MIGRATIONS = {0: _migrate_0_to_1}


def migrate_settings(data: dict[str, Any]) -> dict[str, Any]:
    version = int(data.get("schema_version", 0))
    if version > SCHEMA_VERSION:
        # fichier plus récent : on lit ce qu'on comprend sans rien casser
        return data
    while version < SCHEMA_VERSION:
        data = MIGRATIONS[version](data)
        version = int(data.get("schema_version", version + 1))
    return data


# ---------------------------------------------------------------------- E/S
def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Écrit un fichier texte de façon atomique (fichier temporaire + ``os.replace``)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="\n") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_settings(path: Path | None = None) -> Settings:
    path = Path(path) if path is not None else get_settings_path()
    if not path.exists():
        return Settings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return Settings()
        return Settings.from_dict(data)
    except (OSError, ValueError):
        return Settings()


def save_settings(settings: Settings, path: Path | None = None) -> Path:
    path = Path(path) if path is not None else get_settings_path()
    atomic_write_text(path, json.dumps(settings.to_dict(), indent=2, ensure_ascii=False))
    return path
