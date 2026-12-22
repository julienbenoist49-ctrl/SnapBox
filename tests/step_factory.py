"""STEP composé de référence, écrit par XCAF : sous-ensembles emboîtés, noms, couleurs et positions à deux niveaux."""
from pathlib import Path

from OCP.IFSelect import IFSelect_RetDone
from OCP.Quantity import Quantity_Color, Quantity_TOC_sRGB
from OCP.STEPCAFControl import STEPCAFControl_Writer
from OCP.TCollection import TCollection_ExtendedString
from OCP.TDataStd import TDataStd_Name
from OCP.TDocStd import TDocStd_Document
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFDoc import XCAFDoc_ColorSurf, XCAFDoc_DocumentTool

from src.core import geometry as geo
from src.core import transform as tf

RED, BLUE = (0.9, 0.1, 0.1), (0.1, 0.2, 0.9)


def socket_shape(washer_z: float = -10.0, nut_z: float = -14.0):
    """Douille 4 mm fournie avec sa rondelle (1 mm) et son écrou (3 mm), « en éclaté » : collerette posée en Z = 0, fût Ø 8
    vers −Z ; ``washer_z`` et ``nut_z`` sont les cotes du dessus de la rondelle et de l'écrou."""
    def ring(outer, inner, height, z):
        return geo.safe_cut(geo.cylinder(outer, height, (0, 0, z - height)), [geo.cylinder(inner, height + 2, (0, 0, z - height - 1))])

    body = geo.safe_fuse([geo.cylinder(6.0, 4.0), geo.cylinder(4.0, 25.0, (0, 0, -25.0))])
    return geo.make_compound([body, ring(7.0, 4.1, 1.0, washer_z), ring(6.5, 4.1, 3.0, nut_z)])


def write_nested_step(path) -> Path:
    """Ensemble « Coffret » : un capot rouge, et un sous-ensemble « Carte » déplacé contenant deux broches bleues décalées."""
    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    shapes, colors = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main()), XCAFDoc_DocumentTool.ColorTool_s(doc.Main())

    def named(label, text):
        TDataStd_Name.Set_s(label, TCollection_ExtendedString(text))
        return label

    def at(x, y, z):
        return tf.to_location(tf.translation(x, y, z))

    cover = named(shapes.AddShape(geo.box(40.0, 30.0, 2.0), False), "Capot")
    pin = named(shapes.AddShape(geo.cylinder(1.5, 8.0), False), "Broche")
    for label, rgb in ((cover, RED), (pin, BLUE)):
        colors.SetColor(label, Quantity_Color(*rgb, Quantity_TOC_sRGB), XCAFDoc_ColorSurf)
    board = named(shapes.NewShape(), "Carte")
    for x in (5.0, 15.0):
        shapes.AddComponent(board, pin, at(x, 0.0, 0.0))
    top = named(shapes.NewShape(), "Coffret")
    shapes.AddComponent(top, cover, TopLoc_Location())
    shapes.AddComponent(top, board, at(0.0, 10.0, 20.0))
    shapes.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    writer.SetColorMode(True)
    writer.SetNameMode(True)
    writer.Transfer(doc)
    assert writer.Write(str(path)) == IFSelect_RetDone
    return Path(path)


def write_rack_step(path, modules: int = 10) -> Path:
    """Composant « lourd » : un châssis percé de 60 trous et ``modules`` modules, de trois solides colorés chacun."""
    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    shapes, colors = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main()), XCAFDoc_DocumentTool.ColorTool_s(doc.Main())

    def solid(shape, name, rgb):
        label = shapes.AddShape(shape, False)
        TDataStd_Name.Set_s(label, TCollection_ExtendedString(name))
        colors.SetColor(label, Quantity_Color(*rgb, Quantity_TOC_sRGB), XCAFDoc_ColorSurf)
        return label

    width = 20.0 * modules
    holes = [geo.cylinder(1.5, 10.0, (6.0 + i * (width - 12.0) / 29.0, y, -4.0)) for i in range(30) for y in (4.0, 56.0)]
    frame = solid(geo.safe_cut(geo.box(width, 60.0, 2.0), holes), "Châssis", (0.7, 0.7, 0.72))
    board = solid(geo.box(16.0, 44.0, 1.6), "Circuit", (0.1, 0.45, 0.2))
    body = solid(geo.safe_cut(geo.box(12.0, 20.0, 14.0), [geo.cylinder(3.0, 30.0, (6.0, 10.0, -5.0))]), "Bornier", (0.1, 0.1, 0.1))
    knob = solid(geo.cylinder(3.5, 9.0), "Bouton", RED)
    top = shapes.NewShape()
    TDataStd_Name.Set_s(top, TCollection_ExtendedString("Rack"))
    shapes.AddComponent(top, frame, TopLoc_Location())
    for i in range(modules):
        for label, x, y, z in ((board, 2.0, 8.0, 5.0), (body, 4.0, 12.0, 7.0), (knob, 10.0, 42.0, 7.0)):
            shapes.AddComponent(top, label, tf.to_location(tf.translation(20.0 * i + x, y, z)))
    shapes.UpdateAssemblies()
    writer = STEPCAFControl_Writer()
    writer.SetColorMode(True)
    writer.SetNameMode(True)
    writer.Transfer(doc)
    assert writer.Write(str(path)) == IFSelect_RetDone
    return Path(path)


def import_into(library, path):
    """Importe un STEP, le compile dans la bibliothèque et retourne sa définition."""
    from src.core.component import ComponentDefinition
    from src.core.step_io import import_cad

    res = import_cad(path)
    d = ComponentDefinition(name=res.name, face_colors=dict(res.face_colors), bodies=list(res.bodies))
    library.save(d, res.shape)
    return d
