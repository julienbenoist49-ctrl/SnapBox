"""Projet .sasm (JSON versionné, relations et cotes persistantes) et archive Pack & Go .sasmz."""
from __future__ import annotations

import json
import zipfile

import pytest

from src.core import commands as C
from src.core.constraints import SupportRelation
from src.core.document import Document
from src.core.library import Library
from src.core.machining import hole_op
from src.core.project import load_sasm, migrate_project, open_sasmz, pack_and_go, save_sasm, used_component_ids
from src.core.settings import Settings


def test_sasm_roundtrip_keeps_relations_ops_overrides(assembled, tmp_path):
    doc = assembled["doc"]
    rj, plate, screw = assembled["rj"], assembled["plate"], assembled["screw"]
    doc.execute(C.SetColor([screw], (1.0, 0.0, 0.0, 1.0)))
    doc.execute(C.AddOp(plate, hole_op((10, 10, 3), (0, 0, -1), diameter=4.0)))
    doc.execute(C.GroupNodes([screw], "Fixations"))
    path = save_sasm(doc.assembly, tmp_path / "projet.sasm", str(doc.provider.library.directory))
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    asm = load_sasm(path)
    rel = asm.node(rj).constraint
    assert isinstance(rel, SupportRelation)
    assert (rel.du, rel.dv) == pytest.approx((30.0, 25.0))
    assert asm.part(screw).color_override == pytest.approx((1.0, 0.0, 0.0, 1.0))
    assert len(asm.part(plate).ops) == 1 and asm.part(plate).ops[0].diameter == 4.0
    assert any(n.name == "Fixations" for n in asm.nodes.values())
    assert asm.part(rj).source.component_uuid in used_component_ids(asm)
    for nid in doc.assembly.nodes:
        assert asm.world(nid) == pytest.approx(doc.assembly.world(nid), abs=1e-9)


def test_relations_are_reeditable_after_reopen(assembled, tmp_path):
    doc = assembled["doc"]
    path = save_sasm(doc.assembly, tmp_path / "p.sasm")
    doc2 = Document(doc.provider.library, Settings())
    doc2.set_assembly(load_sasm(path), path)
    rj = assembled["rj"]
    before = doc2.assembly.world(rj)
    doc2.execute(C.SetRelation(rj, {"du": 50.0}))
    after = doc2.assembly.world(rj)
    assert abs(after[3] - before[3]) + abs(after[7] - before[7]) == pytest.approx(20.0, abs=1e-6)


def test_migration_unversioned_project():
    legacy = {"name": "Ancien", "nodes": [], "roots": []}
    assert migrate_project(dict(legacy))["schema_version"] == 1


def test_pack_and_go_roundtrip(assembled, tmp_path):
    doc = assembled["doc"]
    lib = doc.provider.library
    archive = pack_and_go(doc.assembly, lib, tmp_path / "projet.sasmz")
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
    assert any(n.endswith(".sasm") for n in names)
    scmps = [n for n in names if n.endswith(".scmp")]
    assert len(scmps) == len(used_component_ids(doc.assembly)) == 2
    # ouverture sur un « autre poste » : bibliothèque vide
    empty = Library(tmp_path / "autre_poste")
    empty.refresh()
    asm, comp_dir = open_sasmz(archive, tmp_path / "cache")
    empty.add_extra_dir(comp_dir)
    empty.refresh()
    for uid in used_component_ids(asm):
        assert uid in empty
    doc2 = Document(empty, Settings())
    doc2.set_assembly(asm, None)
    volumes = [sum(d.provider.volume(p)[0] for p in d.assembly.parts()) for d in (doc, doc2)]
    assert volumes[1] == pytest.approx(volumes[0], rel=1e-6)


def test_missing_component_is_reported(assembled, tmp_path):
    doc = assembled["doc"]
    path = save_sasm(doc.assembly, tmp_path / "p.sasm")
    empty = Library(tmp_path / "vide")
    empty.refresh()
    doc2 = Document(empty, Settings())
    doc2.set_assembly(load_sasm(path), path)
    rj = doc2.assembly.part(assembled["rj"])
    assert doc2.provider.info(rj).missing
