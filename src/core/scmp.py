"""Format composant compilé ``.scmp`` : archive ZIP (``manifest.json``, ``geometry.brep``, ``thumbnail.png`` et le
maillage d'affichage ``vertices.bin``, ``normals.bin``, ``indices.bin``, ``cell_colors.bin``, ``face_ids.bin``, ``edges.bin``).

Le maillage est facultatif : un ``.scmp`` d'une version précédente n'en a pas, il est alors calculé à la première insertion.

Toute écriture est atomique (fichier ``.tmp`` dans le même dossier puis ``os.replace``) afin de
sécuriser une bibliothèque partagée sur un partage réseau entre plusieurs postes.
"""
from __future__ import annotations

import json
import os
import time
import uuid
import zipfile
from pathlib import Path

from OCP.TopoDS import TopoDS_Shape

from . import meshing
from .component import ComponentDefinition
from .geometry import bounds, diagonal, precise_bounds, shape_from_bytes, shape_to_bytes, volume_and_centroid

SCMP_EXT = ".scmp"
MANIFEST = "manifest.json"
GEOMETRY = "geometry.brep"
THUMBNAIL = "thumbnail.png"


class ScmpError(RuntimeError):
    pass


def atomic_write_bytes(path: Path, data: bytes, retries: int = 5) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid.uuid4().hex[:8]}.tmp"
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        try:
            os.fsync(fh.fileno())
        except OSError:
            pass
    delay = 0.05
    for attempt in range(retries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            # fichier momentanément ouvert par un collègue : on réessaie
            if attempt == retries - 1:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            time.sleep(delay)
            delay *= 2


def display_mesh(shape: TopoDS_Shape) -> meshing.MeshData:
    """Maillage d'affichage au réglage de référence (celui qu'embarque le ``.scmp``)."""
    return meshing.tessellate(shape, meshing.adaptive_deflection(diagonal(bounds(shape, False))), meshing.DISPLAY_ANGULAR)


def build_scmp_bytes(definition: ComponentDefinition, shape: TopoDS_Shape, thumbnail: bytes | None = None,
                     mesh: meshing.MeshData | None = None) -> bytes:
    import io

    # encombrement en mm toujours recalculé depuis la géométrie immuable
    definition = definition.copy()
    try:
        definition.bbox = tuple(round(v, 4) for v in precise_bounds(shape))
        definition.volume, definition.centroid = volume_and_centroid(shape)
    except Exception:
        pass
    mesh = mesh or display_mesh(shape)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST, json.dumps(definition.to_manifest(), indent=2, ensure_ascii=False))
        zf.writestr(GEOMETRY, shape_to_bytes(shape))
        if thumbnail:
            zf.writestr(THUMBNAIL, thumbnail)
        colors = meshing.cell_colors(mesh, definition.body_color, definition.face_colors)
        for name, data in meshing.pack_mesh(mesh, meshing.DISPLAY_LINEAR, meshing.DISPLAY_ANGULAR, colors).items():
            zf.writestr(name, data)
    return buf.getvalue()


def write_scmp(path: Path, definition: ComponentDefinition, shape: TopoDS_Shape, thumbnail: bytes | None = None,
               mesh: meshing.MeshData | None = None) -> Path:
    path = Path(path)
    if path.suffix.lower() != SCMP_EXT:
        path = path.with_suffix(SCMP_EXT)
    atomic_write_bytes(path, build_scmp_bytes(definition, shape, thumbnail, mesh))
    return path


def _open(path: Path) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path, "r")
    except (OSError, zipfile.BadZipFile) as exc:
        raise ScmpError(f"composant illisible : {path} ({exc})") from exc


def read_manifest(path: Path) -> ComponentDefinition:
    with _open(Path(path)) as zf:
        try:
            data = json.loads(zf.read(MANIFEST).decode("utf-8"))
        except KeyError as exc:
            raise ScmpError(f"manifest.json absent : {path}") from exc
    return ComponentDefinition.from_manifest(data)


def read_shape(path: Path) -> TopoDS_Shape:
    with _open(Path(path)) as zf:
        try:
            data = zf.read(GEOMETRY)
        except KeyError as exc:
            raise ScmpError(f"géométrie absente : {path}") from exc
    return shape_from_bytes(data)


def read_mesh(path: Path) -> tuple[meshing.MeshData, bytes | None] | None:
    """Maillage précalculé et couleurs par triangle du modèle maître ; ``None`` si l'archive n'en contient pas."""
    with _open(Path(path)) as zf:
        found = meshing.unpack_mesh(zf.read)
        if found is None:
            return None
        try:
            colors = zf.read(meshing.CELL_COLORS)
        except KeyError:
            colors = None
    mesh = found[0]
    return mesh, colors if colors is not None and len(colors) == 4 * mesh.n_triangles else None


def read_scmp(path: Path) -> tuple[ComponentDefinition, TopoDS_Shape]:
    return read_manifest(path), read_shape(path)


def read_thumbnail(path: Path) -> bytes | None:
    try:
        with _open(Path(path)) as zf:
            if THUMBNAIL in zf.namelist():
                return zf.read(THUMBNAIL)
    except ScmpError:
        return None
    return None
