"""Configuration pytest : racine applicative isolée (settings.json, lib/, cache) par session de test."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Aucune écriture dans le dépôt : settings.json, lib/ et cache vont dans un dossier temporaire.
_APP_ROOT = Path(tempfile.mkdtemp(prefix="snapbox_tests_"))
os.environ["SNAPBOX_APP_ROOT"] = str(_APP_ROOT)


@pytest.fixture(scope="session")
def app_root() -> Path:
    return _APP_ROOT


@pytest.fixture(scope="session")
def sample_library(tmp_path_factory):
    """Bibliothèque d'exemple générée une seule fois (RJ45, entretoise, carte, voyant)."""
    from src.core.library import Library
    from src.core.samples import ensure_samples

    directory = tmp_path_factory.mktemp("lib_samples")
    lib = Library(directory)
    ensure_samples(lib)
    lib.refresh()
    return lib


@pytest.fixture()
def library(sample_library, tmp_path):
    """Copie modifiable de la bibliothèque d'exemple."""
    import shutil

    from src.core.library import Library

    target = tmp_path / "lib"
    shutil.copytree(sample_library.directory, target)
    lib = Library(target)
    lib.refresh()
    return lib


def find_uid(lib, text: str) -> str:
    entries = lib.search(text)
    assert entries, f"composant « {text} » introuvable"
    return entries[0].uuid


@pytest.fixture()
def document(library):
    from src.core.document import Document
    from src.core.settings import Settings

    return Document(library, Settings())


@pytest.fixture()
def assembled(document):
    """Platine 160×100×3 + RJ45 posé sur la face supérieure + vis M3 + carte contrôleur."""
    from src.core import commands as C
    from src.core import transform as tf

    doc = document
    lib = doc.provider.library
    cmd = C.InsertGenerated("plate", {"width": 160, "height": 100, "thickness": 3, "corner_radius": 4})
    doc.execute(cmd)
    plate = cmd.created_id
    cmd = C.InsertLibraryComponent(find_uid(lib, "RJ45"))
    doc.execute(cmd)
    rj = cmd.created_id
    top = top_face(doc, plate)
    anchor = next(a for a in doc.provider.info(doc.assembly.part(rj)).anchors if a.kind == "mount")
    x = top.xdir or tf.any_perpendicular(top.normal)
    doc.execute(C.MateNodes(rj, (anchor.origin, anchor.normal, anchor.xdir), plate, (top.center, top.normal, x),
                            support=(top.center, top.normal, x, top.uv_bounds)))
    doc.execute(C.SetRelation(rj, {"du": 30.0, "dv": 25.0}))
    cmd = C.InsertGenerated("fastener", {"type": "iso4762", "size": "M3", "length": 10}, world=tf.translation(60, 0, 20))
    doc.execute(cmd)
    screw = cmd.created_id
    cmd = C.InsertLibraryComponent(find_uid(lib, "contrôleur"), world=tf.translation(0, 0, -40))
    doc.execute(cmd)
    board = cmd.created_id
    return {"doc": doc, "plate": plate, "rj": rj, "screw": screw, "board": board}


def top_face(doc, part_id):
    topo = doc.provider.topology(doc.assembly.part(part_id))
    return max((f for f in topo.face_infos() if f.kind == "plane"), key=lambda f: (round(f.normal[2], 6), f.area))
