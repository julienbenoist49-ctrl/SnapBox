"""DXF R2000 (AC1015) en Python pur : échelle 1:1 en mm, calques CONTOURS / PERCAGES / AXES."""
from __future__ import annotations

from pathlib import Path

from .projection import Arc2D, Circle2D, Drawing, Line2D, Poly2D, Text2D

LAYER_MAP = {
    "contours": "CONTOURS",
    "percages": "PERCAGES",
    "axes": "AXES",
    "aretes_cachees": "ARETES_CACHEES",
    "cotes": "COTES",
}
# nom, couleur ACI, type de ligne
LAYERS = [
    ("0", 7, "Continuous"),
    ("CONTOURS", 7, "Continuous"),
    ("PERCAGES", 5, "Continuous"),
    ("AXES", 1, "CENTER"),
    ("ARETES_CACHEES", 8, "DASHED"),
    ("COTES", 3, "Continuous"),
]


class _Writer:
    def __init__(self):
        self.lines: list[str] = []
        self.handle = 0x100

    def tag(self, code: int, value) -> None:
        if isinstance(value, float):
            value = f"{value:.6f}"
        self.lines.append(f"{code:>3}")
        self.lines.append(str(value))

    def next_handle(self) -> str:
        self.handle += 1
        return f"{self.handle:X}"


def drawing_to_dxf(drawing: Drawing, shift_to_origin: bool = True) -> str:
    x0, y0, x1, y1 = drawing.bounds()
    dx, dy = (-x0, -y0) if shift_to_origin else (0.0, 0.0)
    w = _Writer()
    t = w.tag
    MODEL = "1F"
    PAPER = "1B"

    body = _Writer()
    body.handle = 0x200
    for e in drawing.entities:
        layer = LAYER_MAP.get(e.layer, "0")
        if isinstance(e, Line2D):
            h = body.next_handle()
            for c, v in ((0, "LINE"), (5, h), (330, MODEL), (100, "AcDbEntity"), (8, layer), (100, "AcDbLine"),
                         (10, e.x1 + dx), (20, e.y1 + dy), (30, 0.0), (11, e.x2 + dx), (21, e.y2 + dy), (31, 0.0)):
                body.tag(c, v)
        elif isinstance(e, Circle2D):
            h = body.next_handle()
            for c, v in ((0, "CIRCLE"), (5, h), (330, MODEL), (100, "AcDbEntity"), (8, layer), (100, "AcDbCircle"),
                         (10, e.cx + dx), (20, e.cy + dy), (30, 0.0), (40, e.r)):
                body.tag(c, v)
        elif isinstance(e, Arc2D):
            h = body.next_handle()
            for c, v in ((0, "ARC"), (5, h), (330, MODEL), (100, "AcDbEntity"), (8, layer), (100, "AcDbCircle"),
                         (10, e.cx + dx), (20, e.cy + dy), (30, 0.0), (40, e.r), (100, "AcDbArc"), (50, e.a0), (51, e.a1)):
                body.tag(c, v)
        elif isinstance(e, Poly2D):
            h = body.next_handle()
            for c, v in ((0, "LWPOLYLINE"), (5, h), (330, MODEL), (100, "AcDbEntity"), (8, layer), (100, "AcDbPolyline"),
                         (90, len(e.points)), (70, 0), (43, 0.0)):
                body.tag(c, v)
            for px, py in e.points:
                body.tag(10, px + dx)
                body.tag(20, py + dy)
        elif isinstance(e, Text2D):
            h = body.next_handle()
            halign = {"start": 0, "middle": 1, "end": 2}.get(e.anchor, 1)
            for c, v in ((0, "TEXT"), (5, h), (330, MODEL), (100, "AcDbEntity"), (8, layer), (100, "AcDbText"),
                         (10, e.x + dx), (20, e.y + dy), (30, 0.0), (40, e.height), (1, e.text), (72, halign),
                         (11, e.x + dx), (21, e.y + dy), (31, 0.0), (100, "AcDbText")):
                body.tag(c, v)
    handseed = f"{body.handle + 1:X}"

    # ------------------------------------------------------------ HEADER
    t(0, "SECTION"); t(2, "HEADER")
    t(9, "$ACADVER"); t(1, "AC1015")
    t(9, "$DWGCODEPAGE"); t(3, "ANSI_1252")
    t(9, "$INSBASE"); t(10, 0.0); t(20, 0.0); t(30, 0.0)
    t(9, "$EXTMIN"); t(10, x0 + dx); t(20, y0 + dy); t(30, 0.0)
    t(9, "$EXTMAX"); t(10, x1 + dx); t(20, y1 + dy); t(30, 0.0)
    t(9, "$LIMMIN"); t(10, 0.0); t(20, 0.0)
    t(9, "$LIMMAX"); t(10, max(x1 + dx, 1.0)); t(20, max(y1 + dy, 1.0))
    t(9, "$LTSCALE"); t(40, 1.0)
    t(9, "$INSUNITS"); t(70, 4)
    t(9, "$MEASUREMENT"); t(70, 1)
    t(9, "$HANDSEED"); t(5, handseed)
    t(0, "ENDSEC")
    # ------------------------------------------------------------ CLASSES
    t(0, "SECTION"); t(2, "CLASSES"); t(0, "ENDSEC")
    # ------------------------------------------------------------ TABLES
    t(0, "SECTION"); t(2, "TABLES")
    # VPORT
    t(0, "TABLE"); t(2, "VPORT"); t(5, "8"); t(330, "0"); t(100, "AcDbSymbolTable"); t(70, 1)
    cx, cy = (x0 + x1) / 2 + dx, (y0 + y1) / 2 + dy
    t(0, "VPORT"); t(5, "29"); t(330, "8"); t(100, "AcDbSymbolTableRecord"); t(100, "AcDbViewportTableRecord")
    t(2, "*ACTIVE"); t(70, 0); t(10, 0.0); t(20, 0.0); t(11, 1.0); t(21, 1.0); t(12, cx); t(22, cy)
    t(13, 0.0); t(23, 0.0); t(14, 10.0); t(24, 10.0); t(15, 10.0); t(25, 10.0); t(16, 0.0); t(26, 0.0); t(36, 1.0)
    t(17, 0.0); t(27, 0.0); t(37, 0.0); t(40, max(y1 - y0, 10.0) * 1.2); t(41, 1.6); t(42, 50.0); t(43, 0.0); t(44, 0.0)
    t(50, 0.0); t(51, 0.0); t(71, 0); t(72, 100); t(73, 1); t(74, 3); t(75, 0); t(76, 0); t(77, 0); t(78, 0)
    t(0, "ENDTAB")
    # LTYPE
    t(0, "TABLE"); t(2, "LTYPE"); t(5, "5"); t(330, "0"); t(100, "AcDbSymbolTable"); t(70, 5)
    ltypes = [
        ("14", "ByBlock", "", []),
        ("15", "ByLayer", "", []),
        ("16", "Continuous", "Solid line", []),
        ("17", "DASHED", "Dashed __ __ __", [3.0, -1.5]),
        ("18", "CENTER", "Center ____ _ ____", [8.0, -1.5, 1.5, -1.5]),
    ]
    for h, name, desc, pattern in ltypes:
        t(0, "LTYPE"); t(5, h); t(330, "5"); t(100, "AcDbSymbolTableRecord"); t(100, "AcDbLinetypeTableRecord")
        t(2, name); t(70, 0); t(3, desc); t(72, 65); t(73, len(pattern)); t(40, float(sum(abs(p) for p in pattern)))
        for p in pattern:
            t(49, float(p)); t(74, 0)
    t(0, "ENDTAB")
    # LAYER
    t(0, "TABLE"); t(2, "LAYER"); t(5, "2"); t(330, "0"); t(100, "AcDbSymbolTable"); t(70, len(LAYERS))
    for k, (name, color, ltype) in enumerate(LAYERS):
        t(0, "LAYER"); t(5, f"{0x40 + k:X}"); t(330, "2"); t(100, "AcDbSymbolTableRecord"); t(100, "AcDbLayerTableRecord")
        t(2, name); t(70, 0); t(62, color); t(6, ltype); t(370, -3)
    t(0, "ENDTAB")
    # STYLE
    t(0, "TABLE"); t(2, "STYLE"); t(5, "3"); t(330, "0"); t(100, "AcDbSymbolTable"); t(70, 1)
    t(0, "STYLE"); t(5, "11"); t(330, "3"); t(100, "AcDbSymbolTableRecord"); t(100, "AcDbTextStyleTableRecord")
    t(2, "Standard"); t(70, 0); t(40, 0.0); t(41, 1.0); t(50, 0.0); t(71, 0); t(42, 2.5); t(3, "arial.ttf"); t(4, "")
    t(0, "ENDTAB")
    # VIEW, UCS
    for name, h in (("VIEW", "6"), ("UCS", "7")):
        t(0, "TABLE"); t(2, name); t(5, h); t(330, "0"); t(100, "AcDbSymbolTable"); t(70, 0); t(0, "ENDTAB")
    # APPID
    t(0, "TABLE"); t(2, "APPID"); t(5, "9"); t(330, "0"); t(100, "AcDbSymbolTable"); t(70, 1)
    t(0, "APPID"); t(5, "12"); t(330, "9"); t(100, "AcDbSymbolTableRecord"); t(100, "AcDbRegAppTableRecord")
    t(2, "ACAD"); t(70, 0)
    t(0, "ENDTAB")
    # DIMSTYLE
    t(0, "TABLE"); t(2, "DIMSTYLE"); t(5, "A"); t(330, "0"); t(100, "AcDbSymbolTable"); t(70, 1); t(100, "AcDbDimStyleTable")
    t(0, "DIMSTYLE"); t(105, "27"); t(330, "A"); t(100, "AcDbSymbolTableRecord"); t(100, "AcDbDimStyleTableRecord")
    t(2, "Standard"); t(70, 0)
    t(0, "ENDTAB")
    # BLOCK_RECORD
    t(0, "TABLE"); t(2, "BLOCK_RECORD"); t(5, "1"); t(330, "0"); t(100, "AcDbSymbolTable"); t(70, 2)
    for h, name in ((MODEL, "*Model_Space"), (PAPER, "*Paper_Space")):
        t(0, "BLOCK_RECORD"); t(5, h); t(330, "1"); t(100, "AcDbSymbolTableRecord"); t(100, "AcDbBlockTableRecord")
        t(2, name)
    t(0, "ENDTAB")
    t(0, "ENDSEC")
    # ------------------------------------------------------------ BLOCKS
    t(0, "SECTION"); t(2, "BLOCKS")
    for (bh, eh, owner, name, paper) in (("20", "21", MODEL, "*Model_Space", False), ("1C", "1D", PAPER, "*Paper_Space", True)):
        t(0, "BLOCK"); t(5, bh); t(330, owner); t(100, "AcDbEntity")
        if paper:
            t(67, 1)
        t(8, "0"); t(100, "AcDbBlockBegin"); t(2, name); t(70, 0); t(10, 0.0); t(20, 0.0); t(30, 0.0); t(3, name); t(1, "")
        t(0, "ENDBLK"); t(5, eh); t(330, owner); t(100, "AcDbEntity")
        if paper:
            t(67, 1)
        t(8, "0"); t(100, "AcDbBlockEnd")
    t(0, "ENDSEC")
    # ------------------------------------------------------------ ENTITIES
    t(0, "SECTION"); t(2, "ENTITIES")
    w.lines.extend(body.lines)
    t(0, "ENDSEC")
    # ------------------------------------------------------------ OBJECTS
    t(0, "SECTION"); t(2, "OBJECTS")
    t(0, "DICTIONARY"); t(5, "C"); t(330, "0"); t(100, "AcDbDictionary"); t(281, 1); t(3, "ACAD_GROUP"); t(350, "D")
    t(0, "DICTIONARY"); t(5, "D"); t(330, "C"); t(100, "AcDbDictionary"); t(281, 1)
    t(0, "ENDSEC")
    t(0, "EOF")
    return "\n".join(w.lines) + "\n"


def export_dxf(drawing: Drawing, path: Path | str, shift_to_origin: bool = True) -> Path:
    path = Path(path)
    path.write_text(drawing_to_dxf(drawing, shift_to_origin), encoding="cp1252", errors="replace")
    return path
