"""Travaux du processus de calcul (:mod:`src.core.worker`) : chacun reçoit l'état du projet et rend un résultat transmissible."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

from . import crashlog
from .assembly import Assembly
from .document import Document
from .exporters import export_3mf, export_glb, export_parts, export_step_assembly, export_stl
from .exporters.projection import project_parts
from .exporters.subset import restrict
from .geometry import GeometryError
from .library import Library
from .meshing import MeshStore
from .paths import get_cache_dir
from .settings import Settings
from .worker import partial_path

Progress = Callable[[float, str], None]


def document_state(document, keep: dict) -> dict[str, Any]:
    """Instantané du projet à transmettre, pris dans le fil de l'interface : la suite n'y touche plus."""
    asm = document.assembly
    used = {asm.part(pid).source.shape_key for pid in keep if pid in asm.nodes} - {""}
    library = document.library
    uids = sorted({asm.part(pid).source.component_uuid for pid in keep if pid in asm.nodes} - {""})
    return {
        "assembly": asm.to_dict(embedded=False),
        "shapes": {k: asm.embedded[k] for k in used if k in asm.embedded},
        "library": None if library is None else {
            "directory": str(library.directory), "extra": [str(d) for d in library.extra_dirs], "stamps": {u: library.stamp(u) for u in uids}},
        "settings": document.settings.to_dict(),
        "keep": dict(keep),
    }


class _Session:
    """Ce que le processus garde d'une demande à l'autre."""

    document: Document | None = None
    shapes: dict[str, bytes] = {}


def open_state(state: dict[str, Any]) -> Document:
    doc = _Session.document
    lib = state["library"]
    if doc is None or (doc.library is None) != (lib is None) or (lib is not None and str(doc.library.directory) != lib["directory"]):
        library = Library(lib["directory"], read_only=True) if lib is not None else None
        doc = _Session.document = Document(library, Settings(), MeshStore(get_cache_dir() / "meshes"))
    if lib is not None:
        for d in lib["extra"]:
            doc.library.add_extra_dir(Path(d))
        if any(doc.library.stamp(u) != s for u, s in lib["stamps"].items()):  # relu seulement si un composant a changé
            doc.provider.invalidate_components(doc.library.refresh())
    doc.settings = Settings.from_dict(state["settings"])
    _Session.shapes.update(state["shapes"])
    asm = Assembly.from_dict(state["assembly"])
    asm.embedded = _Session.shapes
    doc.assembly = doc.provider.assembly = asm
    return doc


def explain(task: str, exc: BaseException) -> str:
    if not isinstance(exc, (GeometryError, ValueError)):
        crashlog.log_exception(f"Processus de calcul ({task})", exc, notify=False)
    return crashlog.summary(exc)


# ---------------------------------------------------------------------- travaux
def project(p: dict[str, Any], progress: Progress):
    progress(0.0, "Lecture du projet")
    doc = restrict(open_state(p["state"]), p["state"]["keep"])
    return project_parts(doc, [q.id for q in doc.assembly.parts()], p["dir"], p["xdir"], p["hidden"], p["title"], p["exact"], progress)


def export(p: dict[str, Any], progress: Progress) -> str:
    progress(0.0, "Lecture du projet")
    doc = restrict(open_state(p["state"]), p["state"]["keep"])
    parts = list(doc.assembly.parts())
    if not parts:
        raise GeometryError("Aucune pièce à exporter")
    for i, part in enumerate(parts):
        progress(0.6 * i / len(parts), f"Préparation des pièces ({i + 1}/{len(parts)})")
        doc.provider.shape(part)
    path, fmt, per_part = Path(p["path"]), p["format"], p.get("per_part", False)
    progress(0.6, f"Écriture de {path.name}")
    final, path = path, path if per_part else partial_path(path)
    if fmt == "step":
        export_step_assembly(doc, path, schema=p.get("schema", "AP214"))
    elif fmt in ("iges", "brep"):
        export_parts(doc, [q.id for q in parts], path, fmt, p.get("coords", "world"))
    elif fmt == "stl":
        export_stl(doc, path, deflection=p["deflection"], per_part=per_part)
    elif fmt == "3mf":
        export_3mf(doc, path, deflection=p["deflection"])
    elif fmt == "glb":
        export_glb(doc, path)
    else:
        raise GeometryError(f"format inconnu : {fmt}")
    if not per_part:
        os.replace(path, final)
    progress(1.0, "Terminé")
    return str(final)


def image(p: dict[str, Any], progress: Progress) -> str:
    from ..render import gl_support
    from ..render.offscreen import render_png

    progress(0.0, "Lecture du projet")
    gl_support.apply_mode(p["gl"])
    doc = restrict(open_state(p["state"]), p["state"]["keep"], solid=False)
    progress(0.3, "Calcul de l'image")
    partial = partial_path(p["path"])
    render_png(doc, partial, **p["options"])
    os.replace(partial, p["path"])
    progress(1.0, "Terminé")
    return p["path"]


TASKS: dict[str, Callable[[dict[str, Any], Progress], Any]] = {"project": project, "export": export, "image": image}
