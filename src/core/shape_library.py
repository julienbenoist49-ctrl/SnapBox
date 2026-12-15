"""Formes de découpe partagées ``.sshp`` : un contour 2D réutilisable, rangé dans ``shapes/`` sous la bibliothèque active.

Le dossier peut être un partage réseau : écriture atomique, relecture des seuls fichiers changés, et un fichier illisible
n'empêche jamais les autres de s'afficher. Une forme posée dans une pièce ou un ``.scmp`` y est recopiée : la modifier ou la
supprimer ensuite ne change pas les projets existants.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import profile2d as p2
from .profile2d import Contour, Vec2
from .settings import atomic_write_text

SSHP_EXT = ".sshp"
SCHEMA_VERSION = 1
FOLDER = "shapes"


class ShapeError(ValueError):
    """Forme illisible ou refusée ; le message est destiné à l'utilisateur."""


@dataclass
class SharedShape:
    name: str
    outline: Contour  # contour principal, fermé
    holes: list[Contour] = field(default_factory=list)  # perçages annexes (fixations…)
    anchor: Vec2 = (0.0, 0.0)  # point d'accroche : c'est lui qu'on pose sur la paroi
    category: str = ""
    reference: str = ""
    manufacturer: str = ""
    notes: str = ""
    created: str = ""
    modified: str = ""
    uuid: str = field(default_factory=lambda: str(uuid.uuid4()))

    @classmethod
    def from_contours(cls, name: str, contours: list[Contour], anchor: Vec2 = (0.0, 0.0), **metadata: str) -> "SharedShape":
        """Le plus grand contour devient le contour principal, les autres des perçages annexes."""
        problems = p2.errors(contours)
        if problems:
            raise ShapeError(" ; ".join(problems))
        main = max(range(len(contours)), key=lambda i: abs(p2.area(contours[i])))
        return cls(name.strip() or "Forme spécifique", list(contours[main]), [list(c) for i, c in enumerate(contours) if i != main],
                   (float(anchor[0]), float(anchor[1])), **metadata)

    def contours(self) -> list[Contour]:
        """Contours tels que dessinés."""
        return [self.outline, *self.holes]

    def placed(self) -> list[Contour]:
        """Contours prêts à découper : point d'accroche à l'origine."""
        return [p2.transformed(c, -self.anchor[0], -self.anchor[1]) for c in self.contours()]

    def size(self) -> Vec2:
        x0, x1, y0, y1 = p2.bounds(self.contours())
        return x1 - x0, y1 - y0

    def to_dict(self) -> dict[str, Any]:
        w, h = self.size()
        return {
            "schema_version": SCHEMA_VERSION,
            "uuid": self.uuid,
            "name": self.name,
            "units": "mm",
            "anchor": [round(v, 6) for v in self.anchor],
            "outline": _packed(self.outline),
            "holes": [_packed(c) for c in self.holes],
            "metadata": {"category": self.category, "reference": self.reference, "manufacturer": self.manufacturer, "notes": self.notes,
                         "created": self.created, "modified": self.modified, "width": round(w, 4), "height": round(h, 4)},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SharedShape":
        data = migrate_shape(data)
        try:
            meta = data.get("metadata") or {}
            shape = cls(str(data["name"]), _unpacked(data["outline"]), [_unpacked(c) for c in data.get("holes", [])],
                        tuple(float(v) for v in data.get("anchor", (0.0, 0.0)))[:2],
                        **{k: str(meta.get(k) or "") for k in ("category", "reference", "manufacturer", "notes", "created", "modified")},
                        uuid=str(data["uuid"]))
        except (KeyError, TypeError, ValueError, IndexError) as exc:
            raise ShapeError(f"forme incomplète ou illisible ({exc})") from exc
        problems = p2.errors(shape.contours())
        if problems or len(shape.anchor) != 2:
            raise ShapeError(" ; ".join(problems) or "point d'accroche illisible")
        return shape


def _packed(contour: Contour) -> list[list[float]]:
    return [[round(v[0], 6), round(v[1], 6), round(v[2], 9)] for v in contour]


def _unpacked(points) -> Contour:
    return [(float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0) for p in points]


def migrate_shape(data: Any) -> dict[str, Any]:
    """Amène un fichier d'une version antérieure au format actuel ; refuse ceux d'une version plus récente."""
    if not isinstance(data, dict):
        raise ShapeError("ce fichier n'est pas une forme SnapBox")
    version = data.get("schema_version")
    if not isinstance(version, int) or version < 1:
        raise ShapeError("version du format absente")
    if version > SCHEMA_VERSION:
        raise ShapeError(f"forme enregistrée par une version plus récente de SnapBox (format {version})")
    return data


def read_shape_file(path: Path | str) -> SharedShape:
    try:
        return SharedShape.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ShapeError(f"lecture impossible ({exc})") from exc


def write_shape_file(path: Path | str, shape: SharedShape) -> Path:
    """Écriture atomique : un collègue qui lit le dossier ne voit jamais un fichier à moitié écrit."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, json.dumps(shape.to_dict(), indent=1, ensure_ascii=False))
    return path


@dataclass
class _Entry:
    path: Path
    stamp: tuple[float, int]
    shape: SharedShape


class ShapeLibrary:
    """Formes du dossier ``shapes/`` d'une bibliothèque (``library.shapes``)."""

    def __init__(self, library):
        self._library = library
        self._entries: dict[str, _Entry] | None = None  # jamais lu
        self.errors: list[str] = []

    @property
    def directory(self) -> Path:
        return self._library.directory / FOLDER

    @property
    def read_only(self) -> bool:
        return self._library.read_only

    def refresh(self) -> bool:
        """Relit le dossier (ajouts, changements et suppressions des collègues). Vrai si quelque chose a changé."""
        known = {e.path: e for e in (self._entries or {}).values()}
        found: dict[str, _Entry] = {}
        self.errors = []
        try:
            paths = sorted(self.directory.glob(f"*{SSHP_EXT}")) if self.directory.is_dir() else []
        except OSError as exc:  # partage réseau interrompu : on garde ce qui est déjà connu
            self.errors.append(f"dossier des formes inaccessible ({exc})")
            return False
        for path in paths:
            try:
                st = path.stat()
                stamp = (st.st_mtime, st.st_size)
                old = known.get(path)
                entry = old if old is not None and old.stamp == stamp else _Entry(path, stamp, read_shape_file(path))
            except (OSError, ShapeError) as exc:
                self.errors.append(f"{path.name} : {exc}")
                continue
            found[entry.shape.uuid] = entry
        changed = self._entries is None or {u: (e.path, e.stamp) for u, e in found.items()} != {u: (e.path, e.stamp) for u, e in self._entries.items()}
        self._entries = found
        return changed

    def _known(self) -> dict[str, _Entry]:
        if self._entries is None:
            self.refresh()
        if self._entries is None:  # dossier inaccessible : à relire au prochain accès
            return {}
        return self._entries  # le dictionnaire lui-même, même vide : save() y ajoute

    def shapes(self, text: str = "") -> list[SharedShape]:
        """Formes triées par catégorie puis par nom, filtrées par ``text`` (nom, référence, fabricant, catégorie, notes)."""
        from .library import _fold

        words = _fold(text).split()
        out = []
        for e in self._known().values():
            s = e.shape
            hay = _fold(" ".join((s.name, s.reference, s.manufacturer, s.category, s.notes)))
            if all(w in hay for w in words):
                out.append(s)
        return sorted(out, key=lambda s: (_fold(s.category), _fold(s.name)))

    def get(self, uid: str) -> SharedShape | None:
        e = self._known().get(uid)
        return e.shape if e else None

    def named(self, name: str) -> SharedShape | None:
        """Forme portant déjà ce nom, sans tenir compte des majuscules ni des accents."""
        from .library import _fold

        wanted = _fold(name.strip())
        return next((e.shape for e in self._known().values() if _fold(e.shape.name) == wanted), None)

    def categories(self) -> list[str]:
        return sorted({e.shape.category for e in self._known().values() if e.shape.category}, key=str.lower)

    def save(self, shape: SharedShape) -> SharedShape:
        """Enregistre la forme (remplace celle de même identifiant). Retourne la version enregistrée."""
        from .library import slugify

        self._check_writable()
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        known = self._known().get(shape.uuid)
        shape = replace(shape, created=shape.created or now, modified=now)
        path = known.path if known else self.directory / f"{slugify(shape.name)}_{shape.uuid[:8]}{SSHP_EXT}"
        try:
            write_shape_file(path, shape)
            st = path.stat()
        except OSError as exc:
            raise ShapeError(f"enregistrement impossible ({exc})") from exc
        self._known()[shape.uuid] = _Entry(path, (st.st_mtime, st.st_size), shape)
        return shape

    def delete(self, uid: str) -> None:
        self._check_writable()
        entry = self._known().get(uid)
        if entry is None:
            return
        try:
            entry.path.unlink(missing_ok=True)
        except OSError as exc:
            raise ShapeError(f"suppression impossible ({exc})") from exc
        del self._known()[uid]

    def _check_writable(self) -> None:
        if self.read_only:
            raise ShapeError("la bibliothèque est ouverte en lecture seule")
