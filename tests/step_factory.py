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
