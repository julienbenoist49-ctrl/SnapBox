"""Bibliothèque de composants ``.scmp`` (dossier local, lecteur mappé ou partage UNC).

- inventaire rapide par lecture des seuls ``manifest.json`` ;
- détection des ajouts/modifications faits par des collègues (``refresh`` / F5) ;
- mode lecture seule et écriture atomique ;
- dossiers de repli (composants embarqués d'un Pack & Go ``.sasmz``).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from OCP.TopoDS import TopoDS_Shape

from . import geometry as geo
from .bodies import hidden_faces
from .component import ComponentDefinition, now_iso
from .scmp import SCMP_EXT, ScmpError, read_manifest, read_shape, read_thumbnail, write_scmp


class LibraryError(RuntimeError):
    pass


class ReadOnlyLibraryError(LibraryError):
    pass


@dataclass
class LibraryEntry:
    uuid: str
    path: Path
    definition: ComponentDefinition
    mtime: float
    size: int
    origin: str = "main"  # "main" | "pack"

    @property
    def stamp(self) -> tuple[float, int]:
        return (self.mtime, self.size)


def slugify(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    norm = re.sub(r"[^A-Za-z0-9]+", "_", norm).strip("_")
    return (norm or "composant")[:48]


class Library:
    def __init__(self, directory: Path | str, read_only: bool = False, fallback_message: str = ""):
        self.directory = Path(directory)
        self.read_only = read_only
        self.fallback_message = fallback_message
        self.extra_dirs: list[Path] = []
        self._entries: dict[str, LibraryEntry] = {}
        self._shape_cache: dict[str, tuple[tuple[float, int], TopoDS_Shape]] = {}
        self.errors: list[str] = []

    # ---------------------------------------------------------------- construction
    @classmethod
    def from_settings(cls, settings) -> "Library":
        from .paths import get_library_location

        loc = get_library_location(settings)
        lib = cls(loc.path, loc.read_only, loc.message if loc.is_fallback else "")
        lib.refresh()
        return lib

    def add_extra_dir(self, directory: Path) -> None:
        directory = Path(directory)
        if directory not in self.extra_dirs:
            self.extra_dirs.append(directory)

    # ---------------------------------------------------------------- inventaire
    def _scan_dir(self, directory: Path, origin: str, found: dict[str, LibraryEntry]) -> None:
        if not directory.is_dir():
            return
        for path in sorted(directory.rglob(f"*{SCMP_EXT}")):
            if path.name.startswith("."):
                continue
            try:
                st = path.stat()
                stamp = (st.st_mtime, st.st_size)
                previous = next((e for e in self._entries.values() if e.path == path), None)
                if previous is not None and previous.stamp == stamp:
                    definition = previous.definition
                else:
                    definition = read_manifest(path)
            except (OSError, ScmpError) as exc:
                self.errors.append(f"{path.name} : {exc}")
                continue
            if definition.uuid in found and origin == "pack":
                continue  # la bibliothèque principale est prioritaire
            found[definition.uuid] = LibraryEntry(definition.uuid, path, definition, stamp[0], stamp[1], origin)

    def refresh(self) -> set[str]:
        """Relit le dossier ; retourne les UUID ajoutés, modifiés ou supprimés."""
        self.errors = []
        found: dict[str, LibraryEntry] = {}
        self._scan_dir(self.directory, "main", found)
        for extra in self.extra_dirs:
            self._scan_dir(extra, "pack", found)
        changed = set(found) ^ set(self._entries)
        for uid, entry in found.items():
            old = self._entries.get(uid)
            if old is not None and (old.stamp != entry.stamp or old.path != entry.path):
                changed.add(uid)
                self._shape_cache.pop(uid, None)
        for uid in set(self._entries) - set(found):
            self._shape_cache.pop(uid, None)
        self._entries = found
        return changed

    def entries(self) -> list[LibraryEntry]:
        return sorted(self._entries.values(), key=lambda e: (e.definition.category.lower(), e.definition.name.lower()))

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, uid: str) -> bool:
        return uid in self._entries

    def get(self, uid: str) -> LibraryEntry | None:
        return self._entries.get(uid)

    def definition(self, uid: str) -> ComponentDefinition | None:
        e = self._entries.get(uid)
        return e.definition if e else None

    def shape(self, uid: str) -> TopoDS_Shape:
        entry = self._entries.get(uid)
        if entry is None:
            raise LibraryError(f"composant introuvable dans la bibliothèque : {uid}")
        cached = self._shape_cache.get(uid)
        if cached is not None and cached[0] == entry.stamp:
            return cached[1]
        shape = read_shape(entry.path)
        self._shape_cache[uid] = (entry.stamp, shape)
        return shape

    def thumbnail(self, uid: str) -> bytes | None:
        entry = self._entries.get(uid)
        return read_thumbnail(entry.path) if entry else None

    def categories(self) -> list[str]:
        return sorted({e.definition.category for e in self._entries.values() if e.definition.category}, key=str.lower)

    def search(self, text: str = "", category: str | None = None) -> list[LibraryEntry]:
        words = [w for w in _fold(text).split() if w]
        out = []
        for e in self.entries():
            d = e.definition
            if category and d.category != category:
                continue
            hay = _fold(" ".join([d.name, d.reference, d.category, d.manufacturer, d.supplier, d.description, " ".join(d.tags)]))
            if all(w in hay for w in words):
                out.append(e)
        return out

    # ---------------------------------------------------------------- écriture
    def _check_writable(self) -> None:
        if self.read_only:
            raise ReadOnlyLibraryError("La bibliothèque est ouverte en lecture seule.")

    def path_for(self, definition: ComponentDefinition) -> Path:
        existing = self._entries.get(definition.uuid)
        if existing is not None and existing.origin == "main":
            return existing.path
        return self.directory / f"{slugify(definition.name)}_{definition.uuid[:8]}{SCMP_EXT}"

    def save(self, definition: ComponentDefinition, shape: TopoDS_Shape, thumbnail: bytes | None = None, bump: bool = True) -> Path:
        """Compile un composant en ``.scmp`` (écriture atomique) dans la bibliothèque active."""
        self._check_writable()
        definition = definition.copy()
        if bump and definition.uuid in self._entries:
            definition.revision = self._entries[definition.uuid].definition.revision + 1
        definition.modified = now_iso()
        definition.bbox = tuple(round(v, 4) for v in geo.precise_bounds(shape))
        if thumbnail is None:
            thumbnail = make_thumbnail(shape, definition)
        path = write_scmp(self.path_for(definition), definition, shape, thumbnail)
        st = path.stat()
        self._entries[definition.uuid] = LibraryEntry(definition.uuid, path, definition, st.st_mtime, st.st_size, "main")
        self._shape_cache[definition.uuid] = ((st.st_mtime, st.st_size), shape)
        return path

    def update_definition(self, definition: ComponentDefinition) -> Path:
        """Met à jour métadonnées/couleurs/ancres sans toucher à la géométrie immuable."""
        shape = self.shape(definition.uuid)
        return self.save(definition, shape, thumbnail=None)

    def delete(self, uid: str) -> None:
        self._check_writable()
        entry = self._entries.pop(uid, None)
        self._shape_cache.pop(uid, None)
        if entry is not None and entry.origin == "main":
            try:
                entry.path.unlink()
            except OSError as exc:
                raise LibraryError(f"suppression impossible : {exc}") from exc


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()


def make_thumbnail(shape: TopoDS_Shape, definition: ComponentDefinition, size: int = 128) -> bytes | None:
    from .thumbnail import render_mesh_png

    try:
        b = geo.bounds(shape, False)
        diag = max(geo.bounds_size(b)) or 1.0
        mesh = geo.tessellate(shape, max(0.05, diag / 150.0), 0.6, with_edges=False)
        hidden = hidden_faces(definition.bodies)
        if hidden and len(hidden) < mesh.face_count:
            mesh = mesh.without_faces(hidden, [])
        return render_mesh_png(mesh, definition.face_color, size)
    except Exception:
        return None
