"""Implantation automatique (v0.8, sans Qt) : gabarit de platine (rails DIN + goulottes) et nomenclature -> rails DIN.

Les deux outils produisent la même chose qu'un dépôt *Aimant auto* fait à la main : des pièces posées par une
:class:`~.constraints.SupportRelation` ordinaire (cotes aux bords, réédition, ``.sasm`` inchangés), créées par une seule
commande (:class:`~.commands.InsertPlacedParts`, une seule annulation).

- :func:`equip_items` : sur la face d'une platine, goulottes horizontales en haut, en bas et entre les rangées, goulottes
  verticales sur les côtés (option), un rail DIN centré dans chaque bande.
- :func:`parse_bom` / :func:`match_lines` / :func:`implant_items` : une liste collée depuis Excel ou un CSV (référence,
  quantité, repère) est rapprochée de la bibliothèque par la référence, puis les modules sont clipsés dans l'ordre sur les
  rails choisis, bord à bord, en passant au rail suivant quand l'un est plein.
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from . import snapslide as ss
from . import transform as tf
from .assembly import Part
from .fasteners import duct_wall, generate

RAIL_MIN_BAND = 60.0  # mm : bande minimale autour d'un rail (35 mm + la place d'un module bas)


class LayoutError(RuntimeError):
    pass


# ====================================================================== pose sur un guide
def _place(guide: ss.Guide, target_world: tf.Mat, mover: ss.Mover, pu: float, pv: float = 0.0) -> tuple[tf.Mat, dict]:
    """Repère monde et relation de pose d'une pièce dont l'origine d'accroche est en ``(pu, pv)`` sur ``guide``."""
    session = ss.SlideSession(mover, [], tf.identity())
    session.attach(guide, target_world, position=(pu, pv, 0.0))
    rel = session.relation("edge")
    return session.node_world(), rel.to_dict()


def item(source: str, world: tf.Mat, relation: dict | None, *, generator: str = "", params: dict | None = None,
         uid: str = "", name: str | None = None, **extra) -> dict:
    """Une pièce à créer par :class:`~.commands.InsertPlacedParts` (``extra`` : renseignements pour l'aperçu)."""
    return {"source": source, "generator": generator, "params": dict(params or {}), "uid": uid, "world": world,
            "relation": relation, "name": name, **extra}


# ====================================================================== gabarit de platine
def plate_guide(doc, part_id: str) -> ss.Guide:
    """Face d'équipement d'une platine : la face « dessus » d'une platine générée, sinon la plus grande face plane
    (à surface égale, celle qui regarde le plus vers le haut, puis vers l'observateur)."""
    asm, prov = doc.assembly, doc.provider
    part = asm.nodes.get(part_id)
    if not isinstance(part, Part):
        raise LayoutError("Sélectionnez une platine (une pièce, pas un sous-assemblage).")
    if part.source.kind == "generated" and part.source.generator == "plate":
        p = part.source.params
        w, h, t = float(p.get("width", 100.0)), float(p.get("height", 60.0)), float(p.get("thickness", 2.0))
        return ss.plane_guide(part_id, -1, (0.0, 0.0, t), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (-w / 2, w / 2, -h / 2, h / 2))
    faces = [f for f in prov.topology(part).face_infos() if f.kind == "plane" and f.normal is not None]
    if not faces:
        raise LayoutError(f"« {part.name} » n'a pas de face plane à équiper.")
    world = asm.world(part_id)
    big = max(f.area for f in faces)

    def facing(f):
        n = tf.apply_vector(world, f.normal)
        return (round(f.area / big, 2), round(n[2], 3), round(-n[1], 3))

    f = max(faces, key=facing)
    return ss.plane_guide(part_id, f.index, f.center, f.normal, f.xdir or tf.any_perpendicular(f.normal), f.uv_bounds)


def _generated_mover(generator: str, params: dict, angle: float = 0.0) -> ss.Mover:
    g = generate(generator, params)
    from . import geometry as geo

    return ss.make_mover(g.mount_rules, geo.bounds(g.shape, False), g.anchors, angle=angle)


@dataclass
class EquipPlan:
    rows: int
    band: float  # hauteur libre d'une bande de rail (entre deux goulottes)
    rail_length: float
    items: list[dict] = field(default_factory=list)

    def summary(self) -> str:
        n_ducts = sum(1 for i in self.items if i["generator"] == "wire_duct")
        return (f"{self.rows} rail(s) DIN de {self.rail_length:.0f} mm, {n_ducts} goulotte(s), "
                f"bande de {self.band:.0f} mm par rangée").replace(".", ",")


def equip_dims(doc, plate_id: str, rows: int = 3, duct_width: float = 40.0, margin: float = 10.0,
               side_ducts: bool = True) -> tuple[ss.Guide, float, float, float]:
    """Face équipée, bornes ``u0``/``u1`` des rails et hauteur de bande ; :class:`LayoutError` si ça ne tient pas.
    Sans géométrie : sert aussi au résumé en direct du dialogue."""
    rows = int(rows)
    if rows < 1:
        raise LayoutError("Il faut au moins une rangée de rail.")
    g = plate_guide(doc, plate_id)
    umin, umax, vmin, vmax = g.bounds
    if umax - umin > 1e4 or vmax - vmin > 1e4:
        raise LayoutError("La face choisie n'a pas de bords mesurables.")
    dw = float(duct_width)
    m = max(0.0, float(margin))
    u0, u1 = umin + m + (dw if side_ducts else 0.0), umax - m - (dw if side_ducts else 0.0)
    band = (vmax - vmin - 2 * m - (rows + 1) * dw) / rows
    if u1 - u0 < 50.0:
        raise LayoutError(f"Platine trop étroite : {u1 - u0:.0f} mm entre les goulottes latérales.".replace(".", ","))
    if band < RAIL_MIN_BAND:
        need = 2 * m + (rows + 1) * dw + rows * RAIL_MIN_BAND
        raise LayoutError(f"Pas assez de hauteur pour {rows} rangée(s) : il faudrait {need:.0f} mm, "
                          f"la platine en offre {vmax - vmin:.0f}. Réduisez le nombre de rangées ou la goulotte.")
    return g, u0, u1, band


def equip_plan(doc, plate_id: str, rows: int = 3, duct: tuple[float, float] = (40.0, 60.0), margin: float = 10.0,
               side_ducts: bool = True, profile: str = "TH35-7.5", cover: bool = True) -> EquipPlan:
    """Rails DIN et goulottes d'une platine : ``rows`` bandes, goulottes de section ``duct`` (largeur, hauteur)."""
    rows = int(rows)
    dw, dh = float(duct[0]), float(duct[1])
    m = max(0.0, float(margin))
    g, u0, u1, band = equip_dims(doc, plate_id, rows, dw, m, side_ducts)
    umin, umax, vmin, vmax = g.bounds
    inner = u1 - u0
    tw = doc.assembly.world(plate_id)
    plan = EquipPlan(rows, band, inner)
    duct_params = {"width": dw, "height": dh, "fingers": True, "cover": bool(cover)}
    uc = (u0 + u1) / 2.0
    for k in range(rows + 1):  # goulottes horizontales : bas, entre les rangées, haut
        v = vmin + m + dw / 2.0 + k * (dw + band)
        p = dict(duct_params, length=round(inner, 3))
        world, rel = _place(g, tw, _generated_mover("wire_duct", p), uc, v)
        plan.items.append(item("generated", world, rel, generator="wire_duct", params=p))
    if side_ducts:
        length = round(vmax - vmin - 2 * m, 3)
        for u in (umin + m + dw / 2.0, umax - m - dw / 2.0):
            p = dict(duct_params, length=length)
            world, rel = _place(g, tw, _generated_mover("wire_duct", p, 90.0), u, (vmin + vmax) / 2.0)
            plan.items.append(item("generated", world, rel, generator="wire_duct", params=p))
    for k in range(rows):
        v = vmin + m + dw + band / 2.0 + k * (dw + band)
        p = {"profile": profile, "length": round(inner, 3), "slotted": True}
        world, rel = _place(g, tw, _generated_mover("din_rail", p), uc, v)
        plan.items.append(item("generated", world, rel, generator="din_rail", params=p))
    return plan


# ====================================================================== nomenclature
@dataclass
class BomLine:
    reference: str
    quantity: int = 1
    tag: str = ""
    designation: str = ""
    row: int = 0  # numéro de ligne dans le texte collé (1 = première)

    def tags(self) -> list[str]:
        """Un repère par exemplaire quand la liste en donne autant (« K1, K2, K3 »), sinon le même pour tous."""
        parts = [t for t in re.split(r"[,;/\s]+", self.tag.strip()) if t]
        if len(parts) == self.quantity and self.quantity > 1:
            return parts
        return [self.tag.strip()] * self.quantity


_HEADERS = {
    "reference": ("ref", "reference", "référence", "article", "part", "partnumber", "pn", "code", "refcommande", "commande"),
    "quantity": ("qte", "qté", "qty", "quantite", "quantité", "quantity", "nb", "nombre", "qt"),
    "tag": ("repere", "repère", "tag", "item", "mark", "reperage", "repérage", "designator", "bmk"),
    "designation": ("designation", "désignation", "description", "libelle", "libellé", "nom", "name"),
}


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()


def norm_ref(text: str) -> str:
    """Référence comparable : lettres et chiffres seulement, sans casse ni accents (« 48.52.7.024 » = « 48527024 »)."""
    return re.sub(r"[^a-z0-9]", "", _fold(text or ""))


def _quantity(text: str) -> int | None:
    t = (text or "").strip().replace(",", ".")
    m = re.fullmatch(r"(\d+)(?:\.0+)?\s*(?:x|pc|pcs|u|pce|pces)?", t, re.I)
    return int(m.group(1)) if m else None


def _rows(text: str) -> list[list[str]]:
    lines = [ln for ln in (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    sample = "\n".join(ln for ln in lines if ln.strip())[:4000]
    if "\t" in sample:
        delim = "\t"
    elif sample.count(";") >= sample.count(","):
        delim = ";" if ";" in sample else ","
    else:
        delim = ","
    out = []
    for row in csv.reader(io.StringIO("\n".join(lines)), delimiter=delim):
        out.append([c.strip() for c in row])
    return out


def parse_bom(text: str) -> list[BomLine]:
    """Liste collée (Excel : tabulations ; CSV : « ; » ou « , ») -> lignes. En-tête reconnu par ses mots (Réf., Qté,
    Repère, Désignation…) ; sans en-tête : la colonne de nombres entiers est la quantité, la première autre est la
    référence."""
    rows = _rows(text)
    numbered = [(i + 1, r) for i, r in enumerate(rows) if any(c for c in r)]
    if not numbered:
        return []
    cols: dict[str, int] = {}
    first = numbered[0][1]
    for j, cell in enumerate(first):
        key = re.sub(r"[^a-z]", "", _fold(cell))
        for name, words in _HEADERS.items():
            if name not in cols and any(key == re.sub(r"[^a-z]", "", _fold(w)) for w in words):
                cols[name] = j
    body = numbered[1:] if "reference" in cols or len(cols) >= 2 else numbered
    if "reference" not in cols:
        width = max(len(r) for _n, r in body)
        ints = []  # colonnes de nombres entiers : la quantité est celle des plus petits (une référence peut être un nombre)
        for j in range(width):
            vals = [_quantity(r[j]) for _n, r in body if j < len(r) and r[j]]
            if vals and all(v is not None for v in vals) and max(vals) <= 9999:
                ints.append((max(vals), j))
        qty_col = min(ints)[1] if ints and width > 1 else None
        ref_col = next((j for j in range(width) if j != qty_col and any(j < len(r) and r[j] for _n, r in body)), 0)
        cols = {"reference": ref_col, **({"quantity": qty_col} if qty_col is not None else {})}
    out = []
    for n, r in body:
        def cell(name: str) -> str:
            j = cols.get(name)
            return r[j].strip() if j is not None and j < len(r) else ""

        ref = cell("reference")
        if not ref:
            continue
        q = _quantity(cell("quantity")) if "quantity" in cols else 1
        out.append(BomLine(ref, max(1, q if q is not None else 1), cell("tag"), cell("designation"), n))
    return out


def match_lines(lines: Sequence[BomLine], definitions: Iterable) -> list[tuple[BomLine, str | None]]:
    """Composant de la bibliothèque de chaque ligne : même référence (signes et espaces ignorés), sinon même nom, sinon
    la seule référence qui contient celle de la ligne (ou l'inverse, 5 caractères au moins)."""
    defs = list(definitions)
    by_ref: dict[str, str] = {}
    by_name: dict[str, str] = {}
    for d in defs:
        if norm_ref(d.reference):
            by_ref.setdefault(norm_ref(d.reference), d.uuid)
    for d in defs:  # après toutes les références internes, qui priment
        if norm_ref(d.supplier_ref):
            by_ref.setdefault(norm_ref(d.supplier_ref), d.uuid)
    for d in defs:
        by_name.setdefault(norm_ref(d.name), d.uuid)
    out = []
    for line in lines:
        key = norm_ref(line.reference)
        uid = by_ref.get(key) or by_name.get(key)
        if uid is None and len(key) >= 5:
            near = {u for r, u in by_ref.items() if key in r or (len(r) >= 5 and r in key)}
            uid = near.pop() if len(near) == 1 else None
        out.append((line, uid))
    return out


# ====================================================================== rails DIN
@dataclass
class RailSlot:
    id: str
    guide: ss.Guide
    world: tf.Mat
    reverse: bool  # remplissage depuis l'extrémité « max » : de gauche à droite (ou de haut en bas) dans la vue
    occupied: list[tuple[float, float]] = field(default_factory=list)  # (u0, u1) déjà pris, repère du guide
    end: float = -1e18  # bord du dernier module posé (sens de remplissage) : on ne revient pas en arrière sur un rail

    @property
    def name(self) -> str:
        return self.id


def find_rails(doc, ids: Sequence[str] | None = None) -> list[RailSlot]:
    """Rails DIN : ceux de ``ids`` dans cet ordre, sinon tous ceux du projet, de haut en bas puis de gauche à droite."""
    asm, prov = doc.assembly, doc.provider
    pool = list(ids) if ids else [n.id for n in asm.nodes.values() if isinstance(n, Part) and asm.is_visible(n.id)]
    rails = []
    for pid in pool:
        part = asm.nodes.get(pid)
        if not isinstance(part, Part):
            continue
        info = prov.info(part)
        if not ss.is_rail(info.name, info.category, info.reference, info.guide):
            continue
        world = asm.world(pid)
        guide = ss.rail_guide(pid, prov.local_bounds(part), info.guide)
        ux, _uy, uz = tf.normalize(tf.apply_vector(world, guide.u))
        reverse = ux < -0.5 or (abs(ux) <= 0.5 and uz > 0.5)
        rails.append(RailSlot(pid, guide, world, reverse))
    if not ids:
        def key(r: RailSlot):
            c = tf.apply_point(r.world, r.guide.origin)
            return (-round(c[2], 1), -round(c[1], 1), round(c[0], 1))

        rails.sort(key=key)
    for r in rails:
        r.occupied = _occupied(doc, r)
    return rails


def _occupied(doc, rail: RailSlot) -> list[tuple[float, float]]:
    asm, prov = doc.assembly, doc.provider
    gi = tf.inverse(tf.mul(rail.world, rail.guide.frame()))
    length = rail.guide.bounds[1] - rail.guide.bounds[0]
    half = ss.RAIL_WIDTH / 2.0
    out = []
    for n in asm.nodes.values():
        if not isinstance(n, Part) or n.id == rail.id or not asm.is_visible(n.id):
            continue
        b = tf.transform_bounds(tf.mul(gi, asm.world(n.id)), prov.local_bounds(n))
        if b[3] - b[0] >= ss.COVER * length:  # platine, capot, goulotte parallèle : pas un module du rail
            continue
        if b[5] > 0.5 and b[2] < 150.0 and b[1] < half and b[4] > -half:
            out.append((b[0], b[3]))
    return out


def _fit(rail: RailSlot, lo: float, hi: float, gap: float, margin: float) -> float | None:
    """Origine ``p`` du module (étendue ``[p + lo, p + hi]``) la plus proche du début du rail, après le dernier posé."""
    umin, umax = rail.guide.bounds[0] + margin, rail.guide.bounds[1] - margin
    occ = rail.occupied
    if rail.reverse:  # on remplit depuis l'autre bout : symétrie u -> -u
        umin, umax = -umax, -umin
        occ = [(-b, -a) for a, b in occ]
    start = max(umin - lo, rail.end + gap - lo)
    candidates = sorted({start, *[b + gap - lo for _a, b in occ if b + gap - lo >= start]})
    for p in candidates:
        if p + hi > umax + 1e-6:
            return None
        if all(p + hi <= a - gap + 1e-6 or p + lo >= b + gap - 1e-6 for a, b in occ):
            return p
    return None


def implant_items(doc, matches: Sequence[tuple[BomLine, str | None]], rails: Sequence[RailSlot], gap: float = 0.0,
                  margin: float = 10.0, report: dict[int, str] | None = None) -> tuple[list[dict], list[str]]:
    """Modules de la liste clipsés dans l'ordre sur les rails ; retourne (pièces à créer, lignes non posées).
    ``report`` reçoit, par numéro de ligne, la raison courte d'un module non posé (aperçu du dialogue)."""
    lib = doc.library
    items: list[dict] = []
    skipped: list[str] = []
    if not rails:
        raise LayoutError("Aucun rail DIN : posez-en d'abord un (Rail DIN… ou Équiper la platine…).")

    def skip(line: BomLine, short: str, text: str) -> None:
        skipped.append(f"ligne {line.row} « {line.reference} » : {text}")
        if report is not None:
            report.setdefault(line.row, short)

    k = 0  # rail en cours
    for line, uid in matches:
        d = lib.definition(uid) if (uid and lib is not None) else None
        if d is None:
            skip(line, "introuvable", f"introuvable dans la bibliothèque ({line.quantity} ex.)")
            continue
        if "rail" not in d.mount_rules:
            skip(line, "pas un module DIN", f"« {d.name} » n'a pas le mode de pose « rail DIN » ({line.quantity} ex.)")
            continue
        if not any(d.bbox):
            skip(line, "encombrement inconnu", f"« {d.name} » n'a pas d'encombrement connu")
            continue
        mover = ss.make_mover(d.mount_rules, tuple(d.bbox), d.anchors).for_kind("rail")
        b = mover.box()
        for tag in line.tags():
            placed = False
            while k < len(rails):
                rail = rails[k]
                lo, hi = (-b[1], -b[0]) if rail.reverse else (b[0], b[1])
                p = _fit(rail, lo, hi, gap, margin)
                if p is None:
                    k += 1
                    continue
                rail.end = p + hi  # le suivant commence après celui-ci
                span = (p + lo, p + hi)
                pu = -p if rail.reverse else p
                rail.occupied.append((-span[1], -span[0]) if rail.reverse else span)
                world, rel = _place(rail.guide, rail.world, mover, pu, 0.0)
                name = f"{tag} – {d.name}" if tag else None
                items.append(item("library", world, rel, uid=d.uuid, name=name, row=line.row, rail=k, width=hi - lo))
                placed = True
                break
            if not placed:
                skip(line, "plus de place", f"plus de place sur les rails pour « {d.name} »" + (f" ({tag})" if tag else ""))
    return items, skipped


def rail_room(doc, rail: RailSlot, margin: float = 0.0) -> tuple[float, float]:
    """(longueur utile, longueur libre) d'un rail en mm."""
    umin, umax = rail.guide.bounds[0] + margin, rail.guide.bounds[1] - margin
    used = 0.0
    for a, b in rail.occupied:
        used += max(0.0, min(b, umax) - max(a, umin))
    return umax - umin, max(0.0, umax - umin - used)


__all__ = ["BomLine", "EquipPlan", "LayoutError", "RailSlot", "duct_wall", "equip_dims", "equip_plan", "find_rails", "implant_items",
           "item", "match_lines", "norm_ref", "parse_bom", "plate_guide", "rail_room"]
