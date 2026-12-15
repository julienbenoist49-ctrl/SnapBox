"""Découpes de panneau normalisées : connecteurs, presse-étoupes, boutons, afficheurs, ventilateurs… (sans Qt).

Chaque forme est paramétrique : les cotes proposées sont les valeurs usuelles des constructeurs et restent modifiables.
Origine au centre de la forme, ``x`` vers la droite et ``y`` vers le haut, panneau vu de l'extérieur.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Callable

from . import profile2d as p2
from .profile2d import Contour

Params = dict[str, float]

#: libellé, valeur minimale de chaque cote réglable
FIELDS: dict[str, tuple[str, float]] = {
    "width": ("Largeur", 0.5),
    "bottom": ("Largeur en bas", 0.5),
    "height": ("Hauteur", 0.5),
    "radius": ("Rayon des coins", 0.0),
    "diameter": ("Diamètre", 0.5),
    "flat": ("Cote sur méplat (0 : rond)", 0.0),
    "key_width": ("Ergot : largeur (0 : sans)", 0.0),
    "key_total": ("Ergot : cote totale", 0.0),
    "opening": ("Ouverture Ø", 0.5),
    "pitch": ("Entraxe des fixations", 0.0),
    "pitch_h": ("Entraxe horizontal", -500.0),
    "pitch_v": ("Entraxe vertical", 0.0),
    "offset_y": ("Fenêtre : décalage vertical", -200.0),
    "hole": ("Trous de fixation Ø", 0.0),
}


@dataclass(frozen=True)
class StandardShape:
    key: str
    label: str
    family: str
    params: Params
    build: Callable[[Params], list[Contour]]
    note: str = ""
    variants: tuple[tuple[str, Params], ...] = ()  # sélecteur de la forme (montage, taille de coque…) : cotes remplacées

    def contours(self, values: Params | None = None) -> list[Contour]:
        """Contours pour les cotes ``values`` ; ``ValueError`` si elles sont incompatibles entre elles."""
        return self.build({**self.params, **(values or {})})


def _side_holes(v: Params) -> list[Contour]:
    if v.get("pitch", 0.0) <= 0 or v.get("hole", 0.0) <= 0:
        return []
    return [p2.circle(s * v["pitch"] / 2.0, 0.0, v["hole"]) for s in (-1.0, 1.0)]


def _sub_d(v: Params) -> list[Contour]:
    """Trapèze à flancs inclinés (CEI 60807-3, DIN 41652, MIL-DTL-24308), grand côté en haut, coins arrondis,
    et ses deux fixations sur l'axe horizontal médian. Largeurs et hauteur prises aux sommets avant arrondi."""
    top, low, h = v["width"] / 2.0, v["bottom"] / 2.0, v["height"] / 2.0
    if not 0.0 < low <= top:
        raise ValueError("la largeur en bas doit être positive et au plus égale à la largeur en haut")
    if v.get("pitch", 0.0) > 0.0 and v.get("hole", 0.0) > 0.0 and (v["pitch"] - v["hole"]) / 2.0 <= top:
        raise ValueError("les trous de fixation touchent la découpe : entraxe trop court")
    body = p2.polygon([(-low, -h), (low, -h), (top, h), (-top, h)])
    return [p2.fillet_all(body, v["radius"]) if v["radius"] > 0 else body, *_side_holes(v)]


def _rect(v: Params) -> list[Contour]:
    if v["radius"] * 2.0 > min(v["width"], v["height"]) + 1e-9:
        raise ValueError("rayon des coins trop grand pour cette ouverture")
    return [p2.rectangle(v["width"], v["height"], v["radius"]), *_side_holes(v)]


def _d_hole(v: Params) -> list[Contour]:
    r, flat = v["diameter"] / 2.0, v["flat"]
    if not 0.0 < flat < v["diameter"]:
        raise ValueError("la cote sur méplat doit être inférieure au diamètre")
    y = flat - r  # méplat en haut, à ``flat`` mm du point opposé du cercle
    x = math.sqrt(r * r - y * y)
    return [[(x, y, 0.0), (-x, y, p2.bulge_through((-x, y), (x, y), (0.0, -r)))]]


def _gland(v: Params) -> list[Contour]:
    """Trou rond, ou à un méplat qui empêche le presse-étoupe de tourner."""
    return _d_hole(v) if v["flat"] > 0.0 else [p2.circle(0.0, 0.0, v["diameter"])]


def _keyed_hole(v: Params) -> list[Contour]:
    """Trou rond et encoche d'ergot en haut ; ``key_total`` va du bas du trou au fond de l'encoche (IEC 60947-5-1)."""
    r, half, total = v["diameter"] / 2.0, v["key_width"] / 2.0, v["key_total"]
    if half <= 0.0:
        return [p2.circle(0.0, 0.0, v["diameter"])]
    if half >= r or total <= v["diameter"]:
        raise ValueError("l'ergot doit être plus étroit que le trou, et sa cote totale plus grande que le diamètre")
    y = math.sqrt(r * r - half * half)
    return [[(half, y, 0.0), (half, total - r, 0.0), (-half, total - r, 0.0), (-half, y, p2.bulge_through((-half, y), (half, y), (0.0, -r)))]]


def _display(v: Params) -> list[Contour]:
    """Fenêtre d'afficheur et les quatre trous de sa carte ; le point de pose est le centre des fixations."""
    if v["radius"] * 2.0 > min(v["width"], v["height"]) + 1e-9:
        raise ValueError("rayon des coins trop grand pour cette fenêtre")
    window = p2.rectangle(v["width"], v["height"], v["radius"], 0.0, v["offset_y"])
    if v["hole"] <= 0.0:
        return [window]
    u, w = abs(v["pitch_h"]) / 2.0, v["pitch_v"] / 2.0
    half_w, r = v["width"] / 2.0, v["hole"] / 2.0
    if any(u - r < half_w and abs(y - v["offset_y"]) - r < v["height"] / 2.0 for y in (-w, w)):
        raise ValueError("la fenêtre rejoint les trous de fixation")
    return [window] + [p2.circle(x, y, v["hole"]) for x in (-u, u) for y in (-w, w)]


def _d_size(v: Params) -> list[Contour]:
    """Embase ronde à deux fixations en diagonale (haut gauche et bas droite ; entraxe horizontal négatif : l'autre diagonale)."""
    u, w = v["pitch_h"] / 2.0, v["pitch_v"] / 2.0
    body = [p2.circle(0.0, 0.0, v["diameter"])]
    if v["hole"] <= 0.0:
        return body
    if math.hypot(u, w) < (v["diameter"] + v["hole"]) / 2.0:
        raise ValueError("le trou central rejoint les fixations")
    return body + [p2.circle(-u, w, v["hole"]), p2.circle(u, -w, v["hole"])]


def _fan(v: Params) -> list[Contour]:
    half = v["pitch"] / 2.0
    if math.hypot(half, half) < (v["opening"] + v["hole"]) / 2.0:
        raise ValueError("l'ouverture rejoint les trous de fixation : réduisez son diamètre")
    return [p2.circle(0.0, 0.0, v["opening"])] + [p2.circle(x, y, v["hole"]) for x in (-half, half) for y in (-half, half)]


_CHECK = "Cotes usuelles : à vérifier sur la fiche technique du connecteur."
_ROUGH = "Cotes indicatives, variables d'un fabricant à l'autre : relevez-les sur la fiche technique avant d'usiner."
#: trous de passage : filetages Pg (Ø + 0,3) et métriques (EN 50262)
GLANDS = {"PG7": 12.8, "PG9": 15.5, "PG11": 18.9, "PG13.5": 20.7, "PG16": 22.8, "PG21": 28.6,
          "M12": 12.5, "M16": 16.5, "M20": 20.5, "M25": 25.5, "M32": 32.5}
#: boutons, voyants et arrêts d'urgence : Ø, largeur de l'ergot, cote totale
BUTTONS = {"16": (16.2, 1.7, 17.9), "22": (22.5, 3.2, 24.3), "30": (30.5, 4.8, 33.0)}


#: découpes de panneau Sub-D, d'après NorComp « Panel cutouts D-Sub single, front or back mounted » :
#: coque -> (entraxe des fixations, (largeur en haut, en bas, hauteur, rayon) par l'avant, (idem) par l'arrière)
SUB_D: dict[str, tuple[float, tuple[float, ...], tuple[float, ...]]] = {
    "E": (24.99, (20.70, 15.90, 11.68, 2.40), (20.47, 15.46, 10.67, 2.51)),
    "A": (33.32, (29.00, 24.20, 11.68, 2.40), (28.80, 23.79, 10.67, 2.51)),
    "B": (47.04, (42.80, 38.00, 11.68, 2.40), (42.52, 37.51, 10.67, 2.51)),
    "C": (63.50, (59.20, 54.40, 11.68, 2.40), (59.08, 54.07, 10.67, 2.51)),
    "D": (61.11, (56.80, 52.00, 14.28, 2.40), (56.34, 51.32, 14.10, 2.51)),
}
SUB_D_HOLE = 3.05  # 2 trous, vis M3 ou #4-40
#: connecteurs mixtes (contacts de puissance, coaxiaux ou haute tension) par taille de coque
SUB_D_COMBOS = {"E": "", "A": "3W3, 7W2", "B": "5W5, 13W3, 17W2", "C": "21WA4", "D": "24W7"}
_SUB_D_NOTE = ("Coque {shell}, découpe NorComp : fixations Ø 3,05 (M3 / #4-40) à {pitch:.2f} mm, "
               "R 2,40 par l'avant, 2,51 par l'arrière. " + _CHECK)


def _sub_d_params(shell: str, rear: bool) -> Params:
    pitch, front_dims, rear_dims = SUB_D[shell]
    top, bottom, height, radius = rear_dims if rear else front_dims
    return {"width": top, "bottom": bottom, "height": height, "radius": radius, "pitch": pitch, "hole": SUB_D_HOLE}


_MOUNTS = (("Montage par l'avant (connecteur posé devant la paroi)", False), ("Montage par l'arrière (connecteur derrière la paroi)", True))


def _sub_d_shapes() -> list[StandardShape]:
    """Gamme Sub-D : une entrée par connecteur (densité standard et haute densité), une entrée « mixte » dont la liste
    choisit la coque ; chaque entrée propose le montage par l'avant ou par l'arrière."""
    named = (
        ("de9", "E", "DE-9 (dit « DB9 »)"), ("da15", "A", "DA-15 (dit « DB15 »)"), ("db25", "B", "DB-25"),
        ("dc37", "C", "DC-37 (dit « DB37 »)"), ("dd50", "D", "DD-50 (3 rangées, dit « DB50 »)"),
        ("hd15", "E", "DE-15 HD (HD-15, VGA)"), ("hd26", "A", "DA-26 HD (HD-26)"), ("hd44", "B", "DB-44 HD (HD-44)"),
        ("hd62", "C", "DC-62 HD (HD-62)"), ("hd78", "D", "DD-78 HD (HD-78)"),
    )
    out = [StandardShape(key, f"{name} — coque {shell}", "Sub-D", _sub_d_params(shell, False), _sub_d,
                         _SUB_D_NOTE.format(shell=shell, pitch=SUB_D[shell][0]),
                         tuple((label, _sub_d_params(shell, rear)) for label, rear in _MOUNTS))
           for key, shell, name in named]
    variants = tuple((f"Coque {shell}{f' ({combos})' if combos else ''} — par {'l’arrière' if rear else 'l’avant'}", _sub_d_params(shell, rear))
                     for shell, combos in SUB_D_COMBOS.items() for rear in (False, True))
    out.append(StandardShape("dsub_combo", "Sub-D mixte (combo) — 3W3, 5W5, 7W2, 13W3, 17W2, 21WA4, 24W7", "Sub-D",
                             _sub_d_params("B", False), _sub_d,
                             "Coque et montage : liste au-dessus des cotes. Découpes NorComp, fixations Ø 3,05 "
                             "(M3 / #4-40). " + _CHECK, variants))
    return out


def _glands() -> list[StandardShape]:
    return [StandardShape("gland_" + name.lower().replace(".", "_"), f"Presse-étoupe {name}", "Presse-étoupes",
                          {"diameter": d, "flat": 0.0}, _gland,
                          "Trou de passage pour écrou. Méplat anti-rotation : saisissez la cote sur méplat du presse-étoupe ; 0 = trou rond.")
            for name, d in GLANDS.items()]


def _buttons() -> list[StandardShape]:
    labels = {"16": "Bouton / voyant Ø 16", "22": "Bouton / voyant / arrêt d'urgence Ø 22,5", "30": "Bouton / voyant / arrêt d'urgence Ø 30"}
    return [StandardShape(f"button_{k}", labels[k], "Boutons et voyants", {"diameter": d, "key_width": w, "key_total": t}, _keyed_hole,
                          "Encoche d'ergot anti-rotation selon IEC 60947-5-1. Largeur 0 : trou rond simple.")
            for k, (d, w, t) in BUTTONS.items()]


SHAPES: dict[str, StandardShape] = {s.key: s for s in (
    *_sub_d_shapes(),
    StandardShape("rj45", "RJ45 panneau", "Réseau et USB", {"width": 16.0, "height": 14.0, "radius": 0.5, "pitch": 0.0, "hole": 3.2}, _rect,
                  _CHECK + " Entraxe 0 : sans trous de fixation."),
    StandardShape("usb_b", "USB-B panneau", "Réseau et USB", {"width": 12.5, "height": 11.3, "radius": 0.5, "pitch": 0.0, "hole": 3.2}, _rect,
                  _CHECK + " Entraxe 0 : sans trous de fixation."),
    StandardShape("usb_c", "USB-C panneau", "Réseau et USB", {"width": 9.2, "height": 3.5, "radius": 1.75, "pitch": 0.0, "hole": 3.2}, _rect,
                  _CHECK + " Entraxe 0 : sans trous de fixation."),
    StandardShape("iec_c14", "IEC C14 (10 A) à visser", "Alimentation",
                  {"width": 27.5, "height": 20.0, "radius": 2.0, "pitch": 40.0, "hole": 3.4}, _rect, _CHECK + " Fixations M3."),
    StandardShape("iec_c20", "IEC C20 (16 A) à visser", "Alimentation",
                  {"width": 34.5, "height": 26.5, "radius": 2.5, "pitch": 50.0, "hole": 3.4}, _rect, _ROUGH + " Fixations M3."),
    StandardShape("fuse_5x20", "Porte-fusible 5 × 20", "Alimentation", {"diameter": 12.7, "flat": 11.6}, _gland, _ROUGH),
    *_glands(),
    *_buttons(),
    StandardShape("lcd_16x2", "LCD 16 × 2", "Afficheurs",
                  {"width": 66.0, "height": 16.0, "radius": 0.5, "pitch_h": 75.0, "pitch_v": 31.0, "offset_y": 0.0, "hole": 3.2}, _display,
                  "Fenêtre sur la zone visible. Pour laisser passer le cadre métallique, comptez environ 72 × 25 mm selon le modèle."),
    StandardShape("lcd_20x4", "LCD 20 × 4", "Afficheurs",
                  {"width": 77.0, "height": 25.2, "radius": 0.5, "pitch_h": 93.0, "pitch_v": 55.0, "offset_y": 0.0, "hole": 3.2}, _display,
                  "Fenêtre sur la zone visible. Pour laisser passer le cadre métallique, comptez environ 98 × 41 mm selon le modèle."),
    StandardShape("oled_096", "OLED 0,96\"", "Afficheurs",
                  {"width": 23.0, "height": 12.5, "radius": 0.5, "pitch_h": 23.5, "pitch_v": 23.8, "offset_y": 0.0, "hole": 2.2}, _display, _ROUGH),
    StandardShape("oled_130", "OLED 1,3\"", "Afficheurs",
                  {"width": 31.0, "height": 16.0, "radius": 0.5, "pitch_h": 30.4, "pitch_v": 28.5, "offset_y": 0.0, "hole": 3.2}, _display, _ROUGH),
    StandardShape("xlr", "XLR (embase type D)", "Audio et coaxial", {"diameter": 24.0, "pitch_h": 19.0, "pitch_v": 24.0, "hole": 3.2}, _d_size,
                  _CHECK + " Fixations en diagonale ; entraxe horizontal négatif : l'autre diagonale."),
    StandardShape("speakon", "SpeakON 2/4 pôles (embase type D)", "Audio et coaxial",
                  {"diameter": 24.0, "pitch_h": 19.0, "pitch_v": 24.0, "hole": 3.2}, _d_size,
                  _CHECK + " Les modèles 8 pôles ont une embase plus grande."),
    StandardShape("bnc", "BNC traversée de cloison", "Audio et coaxial", {"diameter": 12.9, "flat": 12.0}, _gland, _ROUGH),
    StandardShape("sma", "SMA traversée de cloison", "Audio et coaxial", {"diameter": 6.5, "flat": 5.9}, _gland, _ROUGH),
    StandardShape("d_hole", "Trou en D (méplat)", "Trou en D", {"diameter": 12.0, "flat": 11.0}, _d_hole,
                  "Cote sur méplat : du méplat au point opposé du cercle."),
    StandardShape("fan40", "Ventilateur 40 × 40", "Ventilateurs", {"opening": 38.0, "pitch": 32.0, "hole": 3.5}, _fan),
    StandardShape("fan60", "Ventilateur 60 × 60", "Ventilateurs", {"opening": 58.0, "pitch": 50.0, "hole": 4.5}, _fan),
    StandardShape("fan80", "Ventilateur 80 × 80", "Ventilateurs", {"opening": 76.0, "pitch": 71.5, "hole": 4.5}, _fan),
)}
