"""Exports maillés : STL binaire (global ou un fichier par pièce), 3MF (mm + couleurs), glTF binaire (GLB)."""
from __future__ import annotations

import json
import re
import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

from OCP.StlAPI import StlAPI_Writer

from .. import geometry as geo
from .. import transform as tf
from ..assembly import Group, Part
from ..geometry import GeometryError
from ..materials import rgba_to_hex


def safe_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" .")
    return cleaned[:80] or "piece"


def export_parts_list(document, ids: list[str] | None, visible_only: bool = True) -> list[Part]:
    asm = document.assembly
    if ids:
        parts: list[Part] = []
        for nid in asm.top_level(ids):
            parts.extend(asm.parts_under(nid))
    else:
        parts = list(asm.parts())
    return [p for p in parts if not visible_only or asm.is_visible(p.id)]


# ---------------------------------------------------------------------- STL
def export_stl(document, path: Path | str, ids: list[str] | None = None, deflection: float = 0.05,
               per_part: bool = False, angular: float = 0.35) -> list[Path]:
    """STL binaire via ``StlAPI_Writer`` ; ``per_part`` écrit un fichier par pièce dans un dossier."""
    asm = document.assembly
    parts = export_parts_list(document, ids)
    if not parts:
        raise GeometryError("Aucune pièce à exporter")
    path = Path(path)
    writer = StlAPI_Writer()
    writer.ASCIIMode = False
    out: list[Path] = []
    for p in parts:
        geo.ensure_mesh(document.provider.shape(p), deflection, angular)
    if per_part:
        folder = path if path.suffix.lower() != ".stl" else path.with_suffix("")
        folder.mkdir(parents=True, exist_ok=True)
        used: set[str] = set()
        for p in parts:
            base = safe_filename(p.name)
            name, k = base, 2
            while name.lower() in used:
                name, k = f"{base}_{k}", k + 1
            used.add(name.lower())
            target = folder / f"{name}.stl"
            if not writer.Write(document.provider.world_shape(asm, p), str(target)):
                raise GeometryError(f"écriture STL en échec : {target.name}")
            out.append(target)
        return out
    compound = geo.make_compound(document.provider.world_shape(asm, p) for p in parts)
    if not writer.Write(compound, str(path)):
        raise GeometryError("écriture STL en échec")
    return [path]


# ---------------------------------------------------------------------- maillages monde
@dataclass
class WorldMesh:
    name: str
    positions: list[float] = field(default_factory=list)
    indices: list[int] = field(default_factory=list)
    tri_colors: list[tuple] = field(default_factory=list)


def world_meshes(document, ids: list[str] | None = None, deflection: float = 0.05, weld: bool = True) -> list[WorldMesh]:
    asm = document.assembly
    prov = document.provider
    out = []
    for p in export_parts_list(document, ids):
        mesh = prov.mesh(p, deflection, 0.35)
        body, faces = prov.display_colors(p)
        W = asm.world(p.id)
        wm = WorldMesh(p.name)
        if weld:
            remap: dict[tuple, int] = {}
            local_to_new = []
            pos = mesh.positions
            for i in range(mesh.n_points):
                q = tf.apply_point(W, (pos[3 * i], pos[3 * i + 1], pos[3 * i + 2]))
                key = (round(q[0], 5), round(q[1], 5), round(q[2], 5))
                j = remap.get(key)
                if j is None:
                    j = len(remap)
                    remap[key] = j
                    wm.positions.extend(q)
                local_to_new.append(j)
            idx = [local_to_new[i] for i in mesh.indices]
        else:
            pos = mesh.positions
            for i in range(mesh.n_points):
                wm.positions.extend(tf.apply_point(W, (pos[3 * i], pos[3 * i + 1], pos[3 * i + 2])))
            idx = list(mesh.indices)
        for t in range(len(idx) // 3):
            a, b, c = idx[3 * t], idx[3 * t + 1], idx[3 * t + 2]
            if a == b or b == c or a == c:
                continue
            wm.indices.extend((a, b, c))
            wm.tri_colors.append(tuple(round(v, 4) for v in faces.get(mesh.tri_faces[t], body)))
        out.append(wm)
    return out


# ---------------------------------------------------------------------- 3MF
CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
    "</Types>"
)
RELS = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
    "</Relationships>"
)


def export_3mf(document, path: Path | str, ids: list[str] | None = None, deflection: float = 0.05) -> Path:
    """3MF multi-corps : unité millimètre, un objet par pièce, couleurs par triangle (basematerials)."""
    path = Path(path)
    meshes = world_meshes(document, ids, deflection, weld=True)
    if not meshes:
        raise GeometryError("Aucune pièce à exporter")
    palette: dict[tuple, int] = {}
    for m in meshes:
        for c in m.tri_colors:
            palette.setdefault(c, len(palette))
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<model unit="millimeter" xml:lang="fr-FR" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">',
        '<metadata name="Application">SnapBox</metadata>',
        f"<metadata name=\"Title\">{escape(document.assembly.name)}</metadata>",
        "<resources>",
        '<basematerials id="1">',
    ]
    for color, _i in sorted(palette.items(), key=lambda kv: kv[1]):
        alpha = max(0, min(255, int(round(color[3] * 255))))
        lines.append(f'<base name="Couleur {_i + 1}" displaycolor="{rgba_to_hex(color)}{alpha:02X}"/>')
    lines.append("</basematerials>")
    for k, m in enumerate(meshes):
        oid = k + 2
        first = palette[m.tri_colors[0]] if m.tri_colors else 0
        lines.append(f'<object id="{oid}" type="model" name="{escape(m.name, {chr(34): "&quot;"})}" pid="1" pindex="{first}"><mesh><vertices>')
        p = m.positions
        lines.extend(f'<vertex x="{p[3 * i]:.5f}" y="{p[3 * i + 1]:.5f}" z="{p[3 * i + 2]:.5f}"/>' for i in range(len(p) // 3))
        lines.append("</vertices><triangles>")
        idx = m.indices
        lines.extend(
            f'<triangle v1="{idx[3 * t]}" v2="{idx[3 * t + 1]}" v3="{idx[3 * t + 2]}" pid="1" p1="{palette[m.tri_colors[t]]}"/>'
            for t in range(len(idx) // 3)
        )
        lines.append("</triangles></mesh></object>")
    lines.append("</resources><build>")
    lines.extend(f'<item objectid="{k + 2}"/>' for k in range(len(meshes)))
    lines.append("</build></model>")
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", CONTENT_TYPES)
        zf.writestr("_rels/.rels", RELS)
        zf.writestr("3D/3dmodel.model", "\n".join(lines))
    return path


# ---------------------------------------------------------------------- GLB
def _srgb_to_linear(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _col_major(m: tf.Mat) -> list[float]:
    return [m[0], m[4], m[8], m[12], m[1], m[5], m[9], m[13], m[2], m[6], m[10], m[14], m[3], m[7], m[11], m[15]]


class _GlbBuilder:
    def __init__(self):
        self.bin = bytearray()
        self.buffer_views: list[dict] = []
        self.accessors: list[dict] = []
        self.materials: list[dict] = []
        self.material_index: dict[tuple, int] = {}
        self.meshes: list[dict] = []

    def _view(self, data: bytes, target: int) -> int:
        while len(self.bin) % 4:
            self.bin.append(0)
        offset = len(self.bin)
        self.bin.extend(data)
        self.buffer_views.append({"buffer": 0, "byteOffset": offset, "byteLength": len(data), "target": target})
        return len(self.buffer_views) - 1

    def accessor_vec3(self, values: list[float]) -> int:
        n = len(values) // 3
        view = self._view(struct.pack(f"<{len(values)}f", *values), 34962)
        xs, ys, zs = values[0::3], values[1::3], values[2::3]
        self.accessors.append({
            "bufferView": view, "componentType": 5126, "count": n, "type": "VEC3",
            "min": [min(xs), min(ys), min(zs)], "max": [max(xs), max(ys), max(zs)],
        })
        return len(self.accessors) - 1

    def accessor_indices(self, values: list[int]) -> int:
        view = self._view(struct.pack(f"<{len(values)}I", *values), 34963)
        self.accessors.append({"bufferView": view, "componentType": 5125, "count": len(values), "type": "SCALAR"})
        return len(self.accessors) - 1

    def material(self, rgba: tuple, metallic: float = 0.1, roughness: float = 0.6) -> int:
        key = (tuple(round(c, 4) for c in rgba), metallic, roughness)
        idx = self.material_index.get(key)
        if idx is not None:
            return idx
        mat = {
            "name": f"SnapBox_{rgba_to_hex(rgba)[1:]}",
            "pbrMetallicRoughness": {
                "baseColorFactor": [_srgb_to_linear(rgba[0]), _srgb_to_linear(rgba[1]), _srgb_to_linear(rgba[2]), float(rgba[3])],
                "metallicFactor": metallic,
                "roughnessFactor": roughness,
            },
            "doubleSided": True,
        }
        if rgba[3] < 0.999:
            mat["alphaMode"] = "BLEND"
        self.materials.append(mat)
        self.material_index[key] = len(self.materials) - 1
        return self.material_index[key]

    def add_mesh(self, name: str, mesh: geo.MeshData, body: tuple, faces: dict[int, tuple], metallic: float) -> int:
        groups: dict[tuple, list[int]] = {}
        for t, fi in enumerate(mesh.tri_faces):
            groups.setdefault(tuple(faces.get(fi, body)), []).append(t)
        primitives = []
        pos, nor, idx = mesh.positions, mesh.normals, mesh.indices
        for color, tris in groups.items():
            remap: dict[int, int] = {}
            p_out: list[float] = []
            n_out: list[float] = []
            i_out: list[int] = []
            for t in tris:
                for k in range(3):
                    v = idx[3 * t + k]
                    j = remap.get(v)
                    if j is None:
                        j = len(remap)
                        remap[v] = j
                        p_out.extend(pos[3 * v:3 * v + 3])
                        n_out.extend(nor[3 * v:3 * v + 3])
                    i_out.append(j)
            primitives.append({
                "attributes": {"POSITION": self.accessor_vec3(p_out), "NORMAL": self.accessor_vec3(n_out)},
                "indices": self.accessor_indices(i_out),
                "material": self.material(color, metallic),
                "mode": 4,
            })
        self.meshes.append({"name": name, "primitives": primitives})
        return len(self.meshes) - 1


def export_glb(document, path: Path | str, ids: list[str] | None = None, deflection: float = 0.08) -> Path:
    """glTF 2.0 binaire : instances partagées, hiérarchie conservée, Z-haut -> Y-haut, mm -> m."""
    from ..materials import material_or_default

    path = Path(path)
    asm = document.assembly
    prov = document.provider
    builder = _GlbBuilder()
    nodes: list[dict] = []
    mesh_cache: dict[tuple, int] = {}

    def add(nid: str, local: tf.Mat) -> int | None:
        node = asm.nodes[nid]
        if not node.visible:
            return None
        entry: dict = {"name": node.name, "matrix": _col_major(local)}
        if isinstance(node, Group):
            kids = [k for k in (add(c, asm.nodes[c].local) for c in node.children) if k is not None]
            if not kids:
                return None
            entry["children"] = kids
        else:
            assert isinstance(node, Part)
            info = prov.info(node)
            body, faces = prov.display_colors(node, info)
            key = (node.geom_key(), tuple(body), tuple(sorted(faces.items())))
            mi = mesh_cache.get(key)
            if mi is None:
                metallic = material_or_default(info.material).metallic if info.material else 0.1
                mi = builder.add_mesh(info.name or node.name, prov.mesh(node, deflection, 0.4), body, faces, metallic)
                mesh_cache[key] = mi
            entry["mesh"] = mi
        nodes.append(entry)
        return len(nodes) - 1

    roots = asm.top_level(ids) if ids else list(asm.roots)
    children = [k for k in (add(r, asm.world(r) if ids else asm.nodes[r].local) for r in roots) if k is not None]
    if not children:
        raise GeometryError("Aucune pièce visible à exporter")
    # repère racine : millimètres -> mètres, Z vers le haut -> Y vers le haut
    root_m = (0.001, 0.0, 0.0, 0.0, 0.0, 0.0, 0.001, 0.0, 0.0, -0.001, 0.0, 0.0, 0.0, 0.0, 0.0, 1.0)
    nodes.append({"name": asm.name or "SnapBox", "matrix": _col_major(root_m), "children": children})
    gltf = {
        "asset": {"version": "2.0", "generator": "SnapBox"},
        "scene": 0,
        "scenes": [{"name": asm.name or "SnapBox", "nodes": [len(nodes) - 1]}],
        "nodes": nodes,
        "meshes": builder.meshes,
        "materials": builder.materials,
        "accessors": builder.accessors,
        "bufferViews": builder.buffer_views,
        "buffers": [{"byteLength": len(builder.bin)}],
    }
    js = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    js += b" " * ((4 - len(js) % 4) % 4)
    binary = bytes(builder.bin) + b"\x00" * ((4 - len(builder.bin) % 4) % 4)
    total = 12 + 8 + len(js) + 8 + len(binary)
    with open(path, "wb") as fh:
        fh.write(struct.pack("<4sII", b"glTF", 2, total))
        fh.write(struct.pack("<I4s", len(js), b"JSON"))
        fh.write(js)
        fh.write(struct.pack("<I4s", len(binary), b"BIN\x00"))
        fh.write(binary)
    return path
