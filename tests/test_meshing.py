"""Maillage d'affichage : relecture sans recalcul, reprise partielle après usinage, niveaux de détail."""
from __future__ import annotations

import math
import zipfile

import pytest
from step_factory import import_into, write_rack_step

from src.core import bodies as bd
from src.core import commands as C
from src.core import geometry as geo
from src.core import meshing, scmp
from src.core.document import Document
from src.core.library import Library
from src.core.machining import hole_op


def area(mesh) -> float:
    total, p, idx = 0.0, mesh.positions, mesh.indices
    for k in range(0, len(idx), 3):
        a, b, c = (p[3 * idx[k + i]:3 * idx[k + i] + 3] for i in range(3))
        u, v = [b[i] - a[i] for i in range(3)], [c[i] - a[i] for i in range(3)]
        total += 0.5 * math.dist((0, 0, 0), (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]))
    return total


@pytest.fixture(scope="module")
def rack(tmp_path_factory):
    folder = tmp_path_factory.mktemp("rack")
    (folder / "lib").mkdir()
    library = Library(folder / "lib")
    return library, import_into(library, write_rack_step(folder / "rack.step", 6))


def test_mesh_is_stored_in_the_component_and_read_back_as_is(rack, monkeypatch):
    library, d = rack
    path = library.get(d.uuid).path
    with zipfile.ZipFile(path) as z:
        assert {"manifest.json", "geometry.brep", meshing.META} <= set(z.namelist())
    expected = scmp.display_mesh(library.shape(d.uuid))
    fresh = Library(library.directory)
    fresh.refresh()
    monkeypatch.setattr(meshing, "tessellate", lambda *_a, **_k: pytest.fail("maillage recalculé alors qu'il est dans le .scmp"))
    mesh, colors = fresh.mesh(d.uuid)
    assert list(mesh.positions) == pytest.approx(list(expected.positions), abs=1e-4), "réels 32 bits sur le disque"
    assert (mesh.indices, mesh.tri_faces, mesh.edge_offsets) == (expected.indices, expected.tri_faces, expected.edge_offsets)
    assert len(colors) == 4 * mesh.n_triangles and len(set(zip(*[iter(colors)] * 4))) >= 4, "une couleur par sous-pièce"


def test_component_without_mesh_or_with_a_damaged_one_still_opens(rack, tmp_path):
    """Composants d'une version précédente, ou fichier abîmé : le maillage est refait, sans erreur."""
    library, d = rack
    (tmp_path / "lib").mkdir()
    source = library.get(d.uuid).path
    with zipfile.ZipFile(source) as z, zipfile.ZipFile(tmp_path / "lib" / source.name, "w") as out:
        for name in z.namelist():
            if name != meshing.META:
                out.writestr(name, z.read(name))
    assert scmp.read_mesh(tmp_path / "lib" / source.name) is None
    old = Library(tmp_path / "lib")
    old.refresh()
    doc = Document(old)
    cmd = C.InsertLibraryComponent(d.uuid)
    assert doc.execute(cmd)
    assert doc.provider.display_mesh(doc.assembly.part(cmd.created_id)).n_triangles == library.mesh(d.uuid)[0].n_triangles
    members = meshing.pack_mesh(library.mesh(d.uuid)[0], 0.1, 0.5)
    name = max((n for n in members if n != meshing.META), key=lambda n: len(members[n]))
    members[name] = members[name][:-8]
    assert meshing.unpack_mesh(members.__getitem__) is None


def test_drilling_one_body_leaves_the_others_alone(rack):
    library, d = rack
    doc = Document(library)
    cmd = C.InsertLibraryComponent(d.uuid)
    doc.execute(cmd)
    part = doc.assembly.part(cmd.created_id)
    before = doc.provider.volume(part)[0]
    doc.execute(C.AddOp(part.id, hole_op((60.0, 30.0, 2.0), (0, 0, -1), (1, 0, 0), diameter=6.0, depth=2.0)))
    assert not doc.provider.machining_errors(part)
    assert before - doc.provider.volume(part)[0] == pytest.approx(math.pi * 9.0 * 2.0, rel=1e-3)
    cut = geo.cut_bodies(library.shape(d.uuid), [geo.cylinder(3.0, 2.0, (60.0, 30.0, 0.0))])
    assert len(cut.fresh) == 1 and len(cut.kept) == geo.count(library.shape(d.uuid), "face") - geo.count(cut.replaced[0], "face")
    # le maillage repris vaut celui qu'on aurait refait en entier
    patched, full = doc.provider.display_mesh(part), scmp.display_mesh(doc.provider.shape(part))
    assert area(patched) == pytest.approx(area(full), rel=2e-3) and patched.bounds() == pytest.approx(full.bounds(), abs=1e-3)
    assert patched.face_count == full.face_count and {f for f, *_ in patched.face_runs()} == {f for f, *_ in full.face_runs()}
    assert patched.n_edges == full.n_edges
    # les sous-pièces et leurs couleurs suivent
    body, colors = doc.provider.display_colors(part)
    red = next(b for b in bd.leaves(doc.provider.bodies(part)) if b.name.startswith("Bouton"))
    faces = doc.provider.body_faces(part, red.id)
    assert faces and all(colors.get(f, body)[0] > 0.8 and colors.get(f, body)[2] < 0.2 for f in faces)


def test_simplified_levels_keep_the_silhouette(rack):
    library, d = rack
    mesh = library.mesh(d.uuid)[0]
    counts = [meshing.simplified(mesh, n) for n in (160, 80, 40)]
    sizes = [m.n_triangles for m in counts]
    assert mesh.n_triangles >= sizes[0] >= sizes[1] >= sizes[2] > 0 and sizes[2] < mesh.n_triangles
    cell = 120.0 / 40  # longueur du rack
    assert counts[2].bounds() == pytest.approx(mesh.bounds(), abs=cell)
    assert set(counts[2].tri_faces) <= set(mesh.tri_faces), "la face cliquée reste identifiable"


def test_deflection_follows_the_size_of_the_part():
    assert meshing.adaptive_deflection(10.0) == pytest.approx(0.08)
    assert meshing.adaptive_deflection(500.0) == pytest.approx(1.0)
