"""Exports CAO B-Rep : STEP AP214 hiérarchisé (XCAF), STEP/IGES/BREP de pièces isolées usinées."""
from __future__ import annotations

from pathlib import Path

from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.Quantity import Quantity_Color, Quantity_TOC_sRGB
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_AsIs
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDocStd import TDocStd_Document
from OCP.XCAFApp import XCAFApp_Application
from OCP.XCAFDoc import XCAFDoc_ColorType, XCAFDoc_DocumentTool

from .. import geometry as geo
from .. import transform as tf
from ..assembly import Group, Part
from ..geometry import GeometryError
from ..occ import unique_shapes

SCHEMAS = {"AP214": "AP214IS", "AP203": "AP203", "AP242": "AP242DIS"}


def _new_doc() -> TDocStd_Document:
    app = XCAFApp_Application.GetApplication_s()
    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    app.InitDocument(doc)
    try:
        XCAFDoc_DocumentTool.SetLengthUnit_s(doc, 0.001)
    except Exception:  # pragma: no cover
        pass
    return doc


def _set_name(label, name: str) -> None:
    """Nom d'une étiquette. Sans ``True`` (texte multi-octets), OCCT prend chaque octet UTF-8 pour un caractère : « ô » → « Ã´ »."""
    TDataStd_Name.Set_s(label, TCollection_ExtendedString(name, True))


def _qcolor(rgba) -> Quantity_Color:
    return Quantity_Color(float(rgba[0]), float(rgba[1]), float(rgba[2]), Quantity_TOC_sRGB)


def _configure(schema: str) -> None:
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    Interface_Static.SetCVal_s("write.step.schema", SCHEMAS.get(schema, schema))
    Interface_Static.SetIVal_s("write.step.assembly", 1)
    Interface_Static.SetCVal_s("write.step.product.name", "SnapBox")


def _write(doc, path: Path) -> Path:
    writer = STEPCAFControl_Writer()
    writer.SetColorMode(True)
    writer.SetNameMode(True)
    if not writer.Transfer(doc, STEPControl_AsIs):
        raise GeometryError("transfert STEP en échec")
    status = writer.Write(str(path))
    if status != IFSelect_RetDone:
        raise GeometryError(f"écriture STEP en échec ({status})")
    return path


class _PartLabels:
    """Une définition XCAF par géométrie/couleur : les instances identiques sont partagées."""

    def __init__(self, sdoc, document):
        self.shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(sdoc.Main())
        self.color_tool = XCAFDoc_DocumentTool.ColorTool_s(sdoc.Main())
        self.document = document
        self.labels: dict[tuple, object] = {}

    def label_for(self, part: Part, matrix: tf.Mat | None = None):
        prov = self.document.provider
        info = prov.info(part)
        body, faces = prov.display_colors(part, info)
        key = (part.geom_key(), tuple(body), tuple(sorted(faces.items())), matrix)
        lab = self.labels.get(key)
        if lab is not None:
            return lab
        shape = prov.shape(part)
        if matrix is not None:
            shape = geo.transformed_copy(shape, matrix)
        if not shape.Location().IsIdentity():
            # XCAF prendrait une forme déjà placée pour une instance, et ses couleurs seraient perdues à l'écriture
            shape = geo.make_compound([shape])
        lab = self.shape_tool.AddShape(shape, False)
        _set_name(lab, info.name or part.name)
        self.color_tool.SetColor(lab, _qcolor(body), XCAFDoc_ColorType.XCAFDoc_ColorSurf)
        if faces:
            topo_faces = unique_shapes(shape, "face")
            for idx, rgba in faces.items():
                if 0 <= idx < len(topo_faces):
                    sub = self.shape_tool.AddSubShape(lab, topo_faces[idx])
                    if not sub.IsNull():
                        self.color_tool.SetColor(sub, _qcolor(rgba), XCAFDoc_ColorType.XCAFDoc_ColorSurf)
        self.labels[key] = lab
        return lab


def export_step_assembly(document, path: Path | str, root_ids: list[str] | None = None, schema: str = "AP214",
                         visible_only: bool = True, name: str | None = None) -> Path:
    """Assemblage complet hiérarchisé : sous-assemblages, noms, placements, usinages, couleurs."""
    path = Path(path)
    _configure(schema)
    asm = document.assembly
    sdoc = _new_doc()
    labels = _PartLabels(sdoc, document)
    st = labels.shape_tool
    root = st.NewShape()
    _set_name(root, name or asm.name or "SnapBox")
    count = 0

    def add(nid: str, parent_label, location: tf.Mat) -> None:
        nonlocal count
        node = asm.nodes[nid]
        if visible_only and not node.visible:
            return
        if isinstance(node, Group):
            sub = st.NewShape()
            _set_name(sub, node.name)
            for child in node.children:
                add(child, sub, asm.nodes[child].local)
            comp = st.AddComponent(parent_label, sub, tf.to_location(location))
            _set_name(comp, node.name)
        else:
            assert isinstance(node, Part)
            lab = labels.label_for(node)
            comp = st.AddComponent(parent_label, lab, tf.to_location(location))
            _set_name(comp, node.name)
            count += 1

    ids = asm.top_level(root_ids) if root_ids else list(asm.roots)
    for nid in ids:
        add(nid, root, asm.world(nid) if root_ids else asm.nodes[nid].local)
    if count == 0:
        raise GeometryError("Aucune pièce visible à exporter")
    st.UpdateAssemblies()
    return _write(sdoc, path)


def export_parts(document, ids: list[str], path: Path | str, fmt: str = "step", coords: str = "local") -> Path:
    """Pièces isolées (usinées) en STEP, IGES ou BREP ; repère local (fabrication) ou monde."""
    path = Path(path)
    asm = document.assembly
    parts: list[Part] = []
    for nid in ids:
        parts.extend(asm.parts_under(nid))
    if not parts:
        raise GeometryError("Aucune pièce sélectionnée")
    fmt = fmt.lower()

    def placed(p: Part):
        shape = document.provider.shape(p)
        if coords == "world" or len(parts) > 1:
            return geo.moved(shape, asm.world(p.id))
        return shape

    if fmt in ("step", "stp"):
        _configure("AP214")
        sdoc = _new_doc()
        labels = _PartLabels(sdoc, document)
        if len(parts) == 1:
            p = parts[0]
            labels.label_for(p, None if coords == "local" else asm.world(p.id))
        else:
            st = labels.shape_tool
            root = st.NewShape()
            _set_name(root, "Sélection SnapBox")
            for p in parts:
                comp = st.AddComponent(root, labels.label_for(p), tf.to_location(asm.world(p.id)))
                _set_name(comp, p.name)
            st.UpdateAssemblies()
        return _write(sdoc, path)
    if fmt in ("iges", "igs"):
        from OCP.IGESControl import IGESControl_Writer

        w = IGESControl_Writer("MM", 1)
        for p in parts:
            w.AddShape(placed(p))
        w.ComputeModel()
        if not w.Write(str(path)):
            raise GeometryError("écriture IGES en échec")
        return path
    if fmt in ("brep", "brp"):
        shape = placed(parts[0]) if len(parts) == 1 else geo.make_compound(placed(p) for p in parts)
        geo.write_brep(shape, path)
        return path
    raise GeometryError(f"format inconnu : {fmt}")
