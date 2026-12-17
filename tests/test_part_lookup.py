"""Recherche web d'une référence sans API ni clé : adresses de recherche, site personnel, relevé noté en propriétés."""
import json

from src.core import part_lookup as pl
from src.core.component import ComponentDefinition
from src.core.settings import Settings, load_settings, save_settings


def test_search_urls_encode_the_reference_and_only_open_web_addresses():
    assert pl.search_url("https://octopart.com/search?q={ref}", " 1415073-1  C/2 ") == "https://octopart.com/search?q=1415073-1+C%2F2"
    assert pl.search_url("https://exemple.fr/cherche?r=", "A&B") == "https://exemple.fr/cherche?r=A%26B", "sans {ref} : ajoutée"
    for bad in ("", "file:///C:/Windows/system32/calc.exe", "javascript:alert(1)", "ftp://x/{ref}"):
        assert pl.search_url(bad, "X1").startswith(pl.DEFAULT_SEARCH.split("{")[0]), bad
    names = [n for n, _u in pl.sites()]
    assert names[:2] == ["Google", "Octopart"] and {"Mouser", "DigiKey", "Farnell", "RS"} <= set(names)
    mine = pl.sites("https://www.monfournisseur.fr/recherche?q={ref}")
    assert mine[0] == ("monfournisseur.fr", "https://www.monfournisseur.fr/recherche?q={ref}") and len(mine) == len(names) + 1
    assert pl.sites("pas une adresse") == pl.sites(), "site personnel invalide ignoré"


def test_lookup_term_prefers_the_manufacturer_reference():
    d = ComponentDefinition(name="Relais 24 V", reference="REL-24")
    assert pl.lookup_term(d) == "REL-24"
    d.properties = {"réf. FABRICANT": " 1415073-1 "}
    assert pl.lookup_term(d) == "1415073-1", "nom de propriété sans casse"
    assert pl.lookup_term(ComponentDefinition(name="Bornier  à vis", reference="")) == "Bornier à vis"


def test_notes_become_properties_dated_and_never_touch_the_rest():
    d = ComponentDefinition(name="Relais", manufacturer="TE", description="ancienne",
                            properties={"Tension bobine": "24 V DC", "cycle de vie": "Actif", "Remplacement": "X"})
    new = pl.apply_notes(d, {"prop:Cycle de vie": " Obsolète ", "prop:Disponibilité": "Plus  fabriqué",
                             "prop:Remplacement": "", "manufacturer": "TE Connectivity"}, stamp="2026-12-17")
    assert new.properties == {"Tension bobine": "24 V DC", "cycle de vie": "Obsolète", "Disponibilité": "Plus fabriqué",
                              "Vérifié le": "2026-12-17"}, new.properties
    assert new.manufacturer == "TE Connectivity" and new.description == "ancienne"
    assert d.properties["cycle de vie"] == "Actif" and d.manufacturer == "TE", "la définition d'origine est intacte"
    # métadonnées : description multiligne gardée, pas de date sans vérification
    meta = pl.apply_notes(d, {"description": "Relais 1RT\n16 A", "url": " https://te.com/x ", "prop:Réf. fabricant": "1415073-1"})
    assert meta.description == "Relais 1RT\n16 A" and meta.url == "https://te.com/x"
    assert meta.properties["Réf. fabricant"] == "1415073-1" and "Vérifié le" not in meta.properties
    assert pl.apply_notes(d, {"uuid": "pirate", "prop:": "x"}).uuid == d.uuid, "seuls les champs de texte prévus"
    # le statut usuel du cycle de vie est proposé, la valeur actuelle est relue
    assert "Obsolète" in pl.LIFECYCLE_CHOICES and pl.current_value(d, "prop:Cycle de vie") == "Actif"


def test_custom_search_site_is_saved_and_an_old_mouser_key_is_ignored(tmp_path):
    s = Settings()
    assert s.lookup.custom_search == ""
    s.lookup.custom_search = "https://www.monfournisseur.fr/recherche?q={ref}"
    path = save_settings(s, tmp_path / "settings.json")
    assert load_settings(path).lookup.custom_search == s.lookup.custom_search
    data = json.loads(path.read_text(encoding="utf-8"))
    data["lookup"]["mouser_key"] = "ne-doit-pas-revenir"
    path.write_text(json.dumps(data), encoding="utf-8")
    again = load_settings(path)
    assert not hasattr(again.lookup, "mouser_key") and "mouser_key" not in json.dumps(again.to_dict())
