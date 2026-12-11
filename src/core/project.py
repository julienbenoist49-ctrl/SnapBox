"""Fichiers projet : ``.sasm`` (JSON léger versionné) et ``.sasmz`` (Pack & Go autonome)."""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import shutil
import zipfile
from pathlib import Path
from typing import Any

from .assembly import Assembly
from .paths import APP_VERSION, get_cache_dir
from .scmp import SCMP_EXT
from .settings import atomic_write_text

SCHEMA_VERSION = 1
SASM_EXT = ".sasm"
SASMZ_EXT = ".sasmz"


class ProjectError(RuntimeError):
    pass


# ---------------------------------------------------------------------- migrations
def _migrate_0_to_1(d: dict[str, Any]) -> dict[str, Any]:
    """Version 0 (prototype) : liste « parts » à plat, transformations 3x4."""
    d["schema_version"] = 1
    if "assembly" not in d:
        nodes = []
        for p in d.pop("parts", []):
            nodes.append({
                "id": p.get("id"),
                "name": p.get("name", "Pièce"),
                "type": "part",
                "transform": p.get("transform"),
                "visible": p.get("visible", True),
                "source": p.get("source", {"kind": "library", "library_component_id": p.get("component_uuid", "")}),
                "machining": p.get("machining", []),
                "constraint": p.get("constraint"),
            })
        d["assembly"] = {"name": d.get("name", "Projet"), "nodes": nodes, "metadata": {}}
    return d


MIGRATIONS = {0: _migrate_0_to_1}


def migrate_project(d: dict[str, Any]) -> dict[str, Any]:
    version = int(d.get("schema_version", 0))
    while version < SCHEMA_VERSION:
        d = MIGRATIONS[version](d)
        version = int(d.get("schema_version", version + 1))
    return d


# ---------------------------------------------------------------------- .sasm
def used_component_ids(assembly: Assembly) -> list[str]:
    return sorted({p.source.component_uuid for p in assembly.parts() if p.source.kind == "library" and p.source.component_uuid})


def prune_embedded(assembly: Assembly) -> None:
    used = {p.source.shape_key for p in assembly.parts() if p.source.kind == "imported"}
    for key in list(assembly.embedded):
        if key not in used:
            del assembly.embedded[key]


def project_to_dict(assembly: Assembly, library_hint: str = "") -> dict[str, Any]:
    prune_embedded(assembly)
    now = _dt.datetime.now().replace(microsecond=0).isoformat()
    meta = dict(assembly.metadata)
    meta.setdefault("created", now)
    meta["modified"] = now
    assembly.metadata = meta
    return {
        "schema_version": SCHEMA_VERSION,
        "format": "snapbox.project",
        "app": {"name": "SnapBox", "version": APP_VERSION},
        "library_hint": library_hint,
        "components": used_component_ids(assembly),
        "assembly": assembly.to_dict(),
    }


def save_sasm(assembly: Assembly, path: Path, library_hint: str = "") -> Path:
    path = Path(path)
    if path.suffix.lower() != SASM_EXT:
        path = path.with_suffix(SASM_EXT)
    data = project_to_dict(assembly, library_hint)
    atomic_write_text(path, json.dumps(data, indent=1, ensure_ascii=False))
    return path


def project_from_dict(data: dict[str, Any]) -> Assembly:
    data = migrate_project(dict(data))
    if data.get("format", "snapbox.project") != "snapbox.project":
        raise ProjectError("Ce fichier n'est pas un projet SnapBox")
    return Assembly.from_dict(data.get("assembly", {}))


def load_sasm(path: Path) -> Assembly:
    path = Path(path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProjectError(f"Projet illisible : {exc}") from exc
    return project_from_dict(data)


# ---------------------------------------------------------------------- Pack & Go
def pack_and_go(assembly: Assembly, library, path: Path) -> Path:
    """Archive autonome : ``project.sasm`` + copie des ``.scmp`` référencés."""
    path = Path(path)
    if path.suffix.lower() != SASMZ_EXT:
        path = path.with_suffix(SASMZ_EXT)
    data = project_to_dict(assembly, str(getattr(library, "directory", "")))
    missing = []
    tmp = path.with_name(f".{path.name}.tmp")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("project.sasm", json.dumps(data, indent=1, ensure_ascii=False))
        for uid in data["components"]:
            entry = library.get(uid) if library is not None else None
            if entry is None:
                missing.append(uid)
                continue
            zf.write(entry.path, f"components/{uid}{SCMP_EXT}")
        zf.writestr("pack.json", json.dumps({"schema_version": 1, "missing": missing, "app_version": APP_VERSION}, indent=1))
    tmp.replace(path)
    return path


def open_sasmz(path: Path, cache_root: Path | None = None) -> tuple[Assembly, Path]:
    """Extrait un Pack & Go ; retourne (assemblage, dossier des composants embarqués)."""
    path = Path(path)
    digest = hashlib.sha1(str(path.resolve()).encode("utf-8")).hexdigest()[:12]
    target = (cache_root or get_cache_dir()) / "packs" / digest
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(path, "r") as zf:
            data = json.loads(zf.read("project.sasm").decode("utf-8"))
            for name in zf.namelist():
                if name.startswith("components/") and name.endswith(SCMP_EXT):
                    dest = target / Path(name).name
                    with zf.open(name) as src, open(dest, "wb") as out:
                        shutil.copyfileobj(src, out)
    except (OSError, KeyError, zipfile.BadZipFile, ValueError) as exc:
        raise ProjectError(f"Pack & Go illisible : {exc}") from exc
    return project_from_dict(data), target
