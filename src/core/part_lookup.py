"""Recherche d'une référence sur le web et relevé de son statut (sans Qt, sans accès réseau dans SnapBox).

Pas d'API, pas de clé, pas de service tiers : SnapBox ouvre la page de recherche du site choisi **dans le navigateur de
l'utilisateur** (:func:`search_url`), qui lit la fiche et note ce qu'il y voit. Ce relevé devient des propriétés
personnalisées du composant (:func:`apply_notes`) : colonnes de la vue Liste, filtrables (« Cycle de vie » = « Obsolète »,
« Vérifié le » < 2026…). Fonctionne pour tous les composants, qu'ils soient chez un distributeur, chez le fabricant seul ou
nulle part (recherche générale).

Écarté (voir README) : interroger les sites ou un moteur de recherche depuis SnapBox. Sans API, les distributeurs et les
moteurs bloquent les requêtes automatiques (captcha, protection anti-robot) ; une IA locale n'y changerait rien et pèserait
plusieurs Go pour un résultat incertain.
"""
from __future__ import annotations

import datetime as _dt
import urllib.parse

from .component import ComponentDefinition, clean_properties

#: sites proposés dans la fenêtre de recherche (``{ref}`` = référence encodée) ; un site personnel s'ajoute dans les
#: Paramètres (``LookupSettings.custom_search``)
SEARCH_SITES: tuple[tuple[str, str], ...] = (
    ("Google", "https://www.google.com/search?q={ref}"),
    ("Octopart", "https://octopart.com/search?q={ref}"),
    ("Mouser", "https://www.mouser.fr/c/?q={ref}"),
    ("DigiKey", "https://www.digikey.fr/fr/products/result?keywords={ref}"),
    ("Farnell", "https://fr.farnell.com/search?st={ref}"),
    ("RS", "https://fr.rs-online.com/web/c/?searchTerm={ref}"),
)
DEFAULT_SEARCH = SEARCH_SITES[0][1]

# propriétés du relevé (noms stables : ce sont des colonnes et des filtres de la vue Liste)
PROP_MPN = "Réf. fabricant"
PROP_DATASHEET = "Fiche technique"
PROP_LIFECYCLE = "Cycle de vie"
PROP_AVAILABILITY = "Disponibilité"
PROP_REPLACEMENT = "Remplacement"
PROP_CHECKED = "Vérifié le"

#: champs de la fenêtre « Récupérer métadonnées » : clé (champ de la définition ou propriété) → libellé
METADATA_FIELDS: tuple[tuple[str, str], ...] = (
    ("manufacturer", "Fabricant"),
    ("prop:" + PROP_MPN, PROP_MPN),
    ("description", "Description"),
    ("url", "URL produit"),
    ("prop:" + PROP_DATASHEET, PROP_DATASHEET),
)
#: champs de la fenêtre « Vérifier obsolescence / disponibilité » ; « Vérifié le » est daté à l'enregistrement
STATUS_FIELDS: tuple[tuple[str, str], ...] = (
    ("prop:" + PROP_LIFECYCLE, PROP_LIFECYCLE),
    ("prop:" + PROP_AVAILABILITY, PROP_AVAILABILITY),
    ("prop:" + PROP_REPLACEMENT, PROP_REPLACEMENT),
)
#: statuts usuels du cycle de vie (liste modifiable : on peut écrire autre chose)
LIFECYCLE_CHOICES = ("Actif", "Nouveau produit", "Déconseillé (NRND)", "Dernière commande", "Fin de vie", "Obsolète")
_TEXT_FIELDS = {"manufacturer", "description", "url", "supplier", "reference"}


def search_url(template: str, ref: str) -> str:
    """Page de recherche de ``ref`` ; seuls http et https sont ouverts (sinon la recherche générale)."""
    template = (template or "").strip()
    if not template.lower().startswith(("http://", "https://")):
        template = DEFAULT_SEARCH
    q = urllib.parse.quote_plus(" ".join((ref or "").split()))
    return template.replace("{ref}", q) if "{ref}" in template else template + q


def custom_site_name(template: str) -> str:
    """Nom court d'un site personnel d'après son adresse (« monfournisseur.fr »)."""
    host = urllib.parse.urlsplit((template or "").strip()).hostname or ""
    return host.removeprefix("www.") or "Mon site"


def sites(custom: str = "") -> list[tuple[str, str]]:
    """Sites proposés, le site personnel des Paramètres en premier s'il est valide."""
    out = list(SEARCH_SITES)
    custom = (custom or "").strip()
    if custom.lower().startswith(("http://", "https://")):
        out.insert(0, (custom_site_name(custom), custom))
    return out


def lookup_term(d: ComponentDefinition) -> str:
    """Ce qu'on cherche : la référence fabricant si on la connaît, sinon la référence, sinon le nom."""
    return " ".join((prop_value(d, PROP_MPN) or d.reference or d.name or "").split())


def prop_value(d: ComponentDefinition, name: str) -> str:
    folded = name.casefold()
    return next((v for k, v in d.properties.items() if k.casefold() == folded), "")


def current_value(d: ComponentDefinition, key: str) -> str:
    if key.startswith("prop:"):
        return prop_value(d, key[5:])
    return str(getattr(d, key, "") or "") if key in _TEXT_FIELDS else ""


def today_iso() -> str:
    return _dt.date.today().isoformat()


def apply_notes(d: ComponentDefinition, values: dict[str, str], stamp: str | None = None) -> ComponentDefinition:
    """Copie de ``d`` avec le relevé : ``values`` = clé (voir ``*_FIELDS``) → texte saisi.

    Une propriété vidée est retirée, un champ vidé est vidé. ``stamp`` (date ISO, ex. ``today_iso()``) écrit « Vérifié
    le » : à donner quand on enregistre une vérification, même si le statut n'a pas changé (c'est la date qui compte)."""
    out = d.copy()
    props = dict(out.properties)
    for key, raw in values.items():
        value = " ".join(str(raw or "").split()) if key != "description" else str(raw or "").strip()
        if key.startswith("prop:"):
            name = key[5:]
            existing = next((k for k in props if k.casefold() == name.casefold()), name)
            if value:
                props[existing] = value
            else:
                props.pop(existing, None)
        elif key in _TEXT_FIELDS:
            setattr(out, key, value)
    if stamp:
        existing = next((k for k in props if k.casefold() == PROP_CHECKED.casefold()), PROP_CHECKED)
        props[existing] = stamp
    out.properties = clean_properties(props)
    return out
