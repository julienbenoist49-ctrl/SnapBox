# SnapBox

**Assemblage 3D léger de boîtiers, façades, platines et composants**, pour Windows 10/11, en version portable (aucune installation, aucun droit administrateur).

SnapBox n'est pas un modeleur généraliste. Il couvre trois métiers :

1. **Bibliothèque de composants intelligents** (`.scmp`), partageable en réseau. On y importe des STEP fournisseurs, normalisés en millimètres, avec couleurs, points d'aimantation, empreinte de découpe et zone Keep-Out.
2. **Assemblage ultra-fluide** : aimants en 2 clics, cotes aux bords persistantes et modifiables à tout moment, alignement, miroir, réseau, démontage et vue éclatée.
3. **Usinage ciblé et exports** : perçages, découpe d'empreintes et contrôle de collisions. Exports STEP AP214 hiérarchisé, SVG à l'échelle 1:1 (Visio), DXF R2000, 3MF, STL, GLB, PNG, nomenclature CSV et Pack & Go `.sasmz`.

## Installation (version portable)

1. Télécharger `SnapBox-win64-portable.zip` depuis la page [Releases](../../releases).
2. Décompresser l'archive où vous voulez (bureau, clé USB, partage réseau).
3. Lancer `SnapBox\SnapBox.exe`.

Les fichiers de l'application restent dans son dossier :

- `settings.json` : paramètres ;
- `lib\` : bibliothèque locale par défaut ;
- `assets\` : palettes MatLib et normes de visserie ;
- `crash.log` : diagnostic, créé seulement en cas d'erreur. Une erreur imprévue est aussi signalée dans la barre d'état, sans fermer l'application.

Au premier lancement, quatre composants d'exemple sont disponibles dans `lib\` : connecteur RJ45 panneau, entretoise M3x10, carte contrôleur 60x40 et voyant LED.

## Prise en main rapide

1. **Support** : le bouton *Platine* crée une façade, par exemple 160 × 100 × 3 mm en aluminium.
2. **Composant** : ouvrir la **Bibliothèque** (`F3`), puis double-cliquer un composant ou le glisser sur une face. S'il est déposé sur une face plane, il s'y aimante directement.
3. **Aimant 2 clics** (`M`) :
   1. cliquer un connecteur de la pièce mobile (ancre, centre de trou, milieu d'arête…) ;
   2. cliquer un connecteur de la pièce cible.

   La mini-barre propose *Inverser*, *Pivoter 90°* (`R`) et *Décalage*.
4. **Cotes aux bords** : quand une pièce est posée sur une paroi, ses distances aux bords s'affichent en permanence.
   - Cliquer une cote pour saisir une nouvelle valeur, puis `Entrée`.
   - Clic droit sur une cote pour changer le bord de référence ou mesurer au centre ou au bord extérieur.

   Les mêmes champs sont dans l'inspecteur, à droite.
5. **Déplacer et aligner** :
   - *Déplacer* (`T`) affiche le Gizmo et des champs numériques. Un groupe se déplace d'un seul bloc.
   - *Trou sur trou* (`Maj+H`) : cliquer un trou de la pièce à déplacer, puis le trou cible. Options *Inverser*, *Face contre face* et *Décalage*.
   - *Bord sur bord* (`Maj+B`) : cliquer un bord de la pièce à déplacer, puis le bord de référence, avec un décalage en mm si besoin.
   - Pour quitter un outil : flèche *Retour* de la barre d'outils ou de la mini-barre, `Échap`, ou clic droit bref.
6. **Usinage** :
   - *Percer l'empreinte* découpe le profil du composant dans sa paroi, avec le jeu réglable.
   - *Usinage* (`P`) puis clic sur une face plane : la vue se place face à la paroi et l'empreinte suit le pointeur avec ses cotes. Formes disponibles : trou, rectangle, oblong, polygone, encoche.
   - Un clic pose l'empreinte, les champs du panneau droit l'ajustent (distances aux bords, point coté, répétition), `Entrée` valide.
   - Cliquer une arête (*Gauche*, *Droite*, *Haut*, *Bas*) pour mesurer depuis elle, et choisir *Centre de la découpe* ou *Bord extérieur de la découpe*.
   - Cliquer une cote dans la vue pour saisir sa valeur. C'est aussi possible plus tard : sélectionner l'usinage dans l'arborescence suffit à réafficher ses cotes.
   - *Formes* ouvre le **créateur d'empreinte** : tracé sur grille millimétrée, import d'un contour DXF ou SVG à l'échelle 1:1, ou forme normalisée (Sub-D 9/15/25, RJ45, USB-B, USB-C, trou en D, ventilateurs 40, 60 et 80 mm).
   - Chaque opération reste éditable dans l'arborescence, sous la pièce.
7. **Contrôle** : *Collisions* (`F7`) surligne les collisions solides en rouge et les intrusions dans les zones Keep-Out en orange.
8. **Barres d'outils** : les six barres se déplacent, s'ancrent sur les quatre bords ou flottent. Clic droit sur une barre pour en masquer une ou réinitialiser la disposition, qui est mémorisée.
9. **Exports** (`Ctrl+E`) : une seule fenêtre pour les formats 3D, l'image et la nomenclature, sur tout le projet ou sur la sélection.
10. **Plans SVG et DXF** (`Ctrl+Maj+E`) : cocher les pièces, choisir l'orientation, vérifier l'aperçu et ses dimensions, puis enregistrer à l'échelle 1:1.

### Bibliothèque partagée sur le réseau

Dans *Paramètres* (`Ctrl+,`) ▸ *Bibliothèque & réseau* :

- Indiquer un dossier partagé (`\\serveur\CAO\SnapBox_Lib` ou `Z:\…`).
- Cocher *Lecture seule* pour protéger les composants validés par l'équipe.
- Cliquer *Actualiser* (`F5`) dans la bibliothèque pour voir les composants ajoutés par les collègues.

Les écritures sont atomiques (fichier temporaire puis remplacement). Si le partage est indisponible, SnapBox se replie sur `.\lib` et vous prévient.

### Créer un composant depuis un STEP fournisseur

*Bibliothèque ▸ Nouveau depuis STEP…* convertit le modèle en millimètres, qu'il soit en mètres ou en pouces. L'éditeur isolé permet ensuite de :

- **Recaler** l'origine et l'orientation : base, centre, face d'appui ou rotations de 90°.
- Trier les **sous-pièces** d'un STEP composé : masquer ou supprimer celles qui ne servent pas, les recolorer, cocher celles qui percent la paroi.
- **Colorer** les faces avec la palette MatLib, ou une couleur RVB avec opacité.
- Placer les **ancres** d'aimantation.
- Définir l'**empreinte** de découpe (automatique, tableau ou créateur de formes) et la **zone Keep-Out**.

Il reste à cliquer *Compiler dans la bibliothèque*. Modifier un modèle maître met à jour toutes ses instances : couleurs, métadonnées, ancres, Keep-Out.

## Raccourcis clavier

| Touche | Action |
|---|---|
| `1` `2` `3` `4` `5` `6` | Vues Face, Arrière, Gauche, Droite, Dessus, Dessous |
| `0` / `F` | Vue isométrique / Centrer la scène |
| `T` | Déplacer / Transformer |
| `M` | Aimant 2 clics |
| `Maj+H` / `Maj+B` | Aligner trou sur trou / bord sur bord |
| `R` | Pivoter de 90° (pendant l'aimantation) |
| `C` | Cotes aux bords (saisie directe) |
| `P` | Usinage visuel (trous et découpes) |
| `Maj+M` | Pied à coulisse (distance, entraxe, diamètres) |
| `X` | Rayons X |
| `E` | Vue éclatée |
| `S` ou `Espace` | Menu flottant sous le curseur |
| `Échap` ou clic droit bref | Quitter l'outil / annuler le glissement |
| `Suppr` | Supprimer la sélection |
| `Ctrl+D` | Dupliquer |
| `Ctrl+G` / `Ctrl+Maj+G` | Grouper en sous-assemblage / Dissocier |
| `Ctrl+Z` / `Ctrl+Y` | Annuler / Rétablir |
| `Ctrl+N` / `Ctrl+O` / `Ctrl+S` | Nouveau / Ouvrir / Enregistrer |
| `Ctrl+I` | Importer une pièce CAO (STEP, IGES, BREP) |
| `Ctrl+E` / `Ctrl+Maj+E` | Exporter / Export 2D (SVG, DXF) |
| `Ctrl+,` | Paramètres généraux |
| `F3` / `F5` | Bibliothèque / Actualiser la bibliothèque |
| `F7` | Contrôle des collisions |

**Gizmo**

- Glisser une flèche pour déplacer selon un axe, un carré pour glisser dans un plan, un arc pour pivoter.
- Pendant le glissement, taper une valeur puis `Entrée` pour un déplacement exact.
- `Alt` : déplacement libre ; `Maj` : pas fin.

**Souris** : le profil se choisit dans *Paramètres ▸ Navigation 3D & Affichage*.

| Profil | Orbite | Panoramique |
|---|---|---|
| FreeCAD (par défaut) | glisser bouton droit | glisser bouton milieu |
| SolidWorks | glisser bouton milieu | `Ctrl` + bouton milieu |
| Fusion 360 | `Maj` + bouton milieu | glisser bouton milieu |
| SnapBox Classique | glisser bouton gauche dans le vide, ou bouton droit | glisser bouton milieu |

- Le clic gauche sélectionne, la molette zoome vers le curseur.
- Dans tous les profils, molette enfoncée + clic droit : orbite immédiate.
- Un clic droit bref ouvre le menu ; un glissement droit ne l'ouvre jamais.
- Le ViewCube, en haut à droite, oriente la vue : faces, arêtes et coins cliquables, flèches pour tourner de 90°, maison pour la vue isométrique.

## Formats de fichiers

| Extension | Contenu |
|---|---|
| `.scmp` | Composant compilé : ZIP avec `manifest.json` (`schema_version` 1), géométrie B-Rep immuable et miniature PNG |
| `.sasm` | Projet : JSON (`schema_version` 1) avec hiérarchie, matrices, relations et cotes aux bords, couleurs, historique d'usinage |
| `.sasmz` | Pack & Go : le `.sasm` et une copie des `.scmp` utilisés, pour partager un projet complet |

## Dépannage de l'affichage 3D

Certains pilotes graphiques anciens plantent à la création du contexte OpenGL. SnapBox s'en aperçoit au lancement suivant et passe seul en mode de compatibilité : d'abord la carte graphique sans anticrénelage MSAA, puis le rendu logiciel Mesa (plus lent, mais fonctionnel partout). Un message l'indique au démarrage.

Le moteur se choisit aussi à la main dans **Paramètres ▸ Navigation 3D ▸ Moteur de rendu**. **Automatique** efface le repli mémorisé pour réessayer la carte graphique, par exemple après une mise à jour du pilote. Pour un lancement ponctuel en rendu logiciel :

```powershell
$env:SNAPBOX_GL = 'software'; .\SnapBox.exe
```

## Développement

Il faut Python 3.11 (les roues `cadquery-ocp` n'existent pas pour les versions plus récentes) et [uv](https://docs.astral.sh/uv/).

```powershell
uv venv .venv --python 3.11
```

```powershell
uv pip install --python .venv\Scripts\python.exe -r requirements-dev.txt
```

```powershell
.venv\Scripts\python.exe -m src.main
```

```powershell
.venv\Scripts\python.exe -m pytest -q
```

```powershell
.venv\Scripts\python.exe build\build_portable.py
```

La dernière commande produit `dist\SnapBox\SnapBox.exe` et `dist\SnapBox-win64-portable.zip`, puis lance l'auto-test de l'exécutable. Vos fichiers déjà présents dans `dist\SnapBox` (bibliothèque, réglages, sauvegardes, modèles) ne sont ni modifiés ni mis dans l'archive. Si SnapBox est ouvert pendant la compilation, la nouvelle version attend dans `dist\nouveau` : fermez l'application, puis relancez le script avec `--install-only`.

`python -m src.main --selftest` construit l'interface et assemble une démo. Il usine, contrôle les collisions et produit tous les exports, puis quitte avec le code 0 si tout est correct.

### Organisation

```
src/core/      moteur géométrique (OCP), formats, bibliothèque, assemblage, usinage, exports — sans Qt
src/render/    rendu VTK (scène instanciée, caméra, rendu PNG hors écran)
src/ui/        interface PySide6 (fenêtre principale, viewport, arborescence, inspecteur, dialogues)
assets/        palettes MatLib et tables de normes ISO
tests/         suite pytest (géométrie, formats, booléens, assemblage, exports, rendu, auto-test GUI)
build/         spec PyInstaller et script de build portable
```

### Publication

Un tag `v*` déclenche `.github/workflows/release.yml` sur `windows-latest`. Le workflow lance les tests, construit l'exécutable portable avec son auto-test, puis publie `SnapBox-win64-portable.zip` dans la release GitHub.
