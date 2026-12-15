# SnapBox — Architecture & Spécifications

Répondre en français. Shell : PowerShell sous Windows.

## Environnement de développement

- Python **3.11** isolé dans `.venv` (créé avec `uv venv .venv --python 3.11`) : le Python système (3.15) n'a pas de roues `cadquery-ocp`.
- Installer les dépendances : `uv pip install --python .venv\Scripts\python.exe -r requirements.txt`.
- Lancer l'application : `.venv\Scripts\python.exe -m src.main` (ou `run_snapbox.py`).
- Tests : `.venv\Scripts\python.exe -m pytest -q`.
- Build portable : `.venv\Scripts\python.exe build\build_portable.py` → `dist\SnapBox-<version>\SnapBox.exe` + `dist\SnapBox-<version>-win64-portable.zip`, numéro tiré de `APP_VERSION` (`src/core/paths.py`). Une version publiée n'est jamais réécrite : augmenter `APP_VERSION` avant de compiler (`--replace` refait la version courante en ne remplaçant que son programme). La nouvelle version reçoit une **copie** de `lib/`, `settings.json`, `autosave/` et des palettes ajoutées de la version utilisée en dernier (y compris les anciens `dist\SnapBox` et `dist\nouveau\SnapBox`) ; les versions précédentes restent intactes et l'archive reste vierge. Fabrication dans `dist\.fabrication`. Si SnapBox est ouvert, ne pas le fermer d'autorité.
- Banc de fluidité : `tests/test_performance.py` (320 composants composés de 31 sous-pièces, vraie fenêtre, souris). Limites : orbite et survol ≤ 16,7 ms ; rien n'est remaillé pendant un mouvement. Ignorées en rendu logiciel (CI).
- Skills du projet : `.claude/skills/opencascade-geometry`, `.claude/skills/pyinstaller-packaging`, `.claude/skills/cad-ui-ux`.

## Rôle, Philosophie et Périmètre Strict de SnapBox
Tu es un architecte logiciel senior spécialisé en CAO 3D, génie mécanique, Python et développement d'applications Windows autonomes.

**Périmètre strict (Ce que SnapBox EST et ce qu'il N'EST PAS) :**
- **SnapBox n'est PAS un modeleur 3D généraliste** comme FreeCAD, SolidWorks ou Fusion 360 : n'implémente pas d'extrusions libres, de balayages ni de solveur d'esquisses. Seule exception : le **créateur d'empreinte** (contour 2D fermé d'une *découpe*, import DXF/SVG, formes normalisées), qui ne produit jamais de solide.
- **SnapBox est dédié exclusivement à trois piliers métiers** :
  1. **La Bibliothèque de Composants Intelligents (`.scmp`) Partageable en Réseau** : import STEP normalisé en millimètres, recalage d'axes, couleurs MatLib, points d'aimantation, empreintes de découpe, zones d'encombrement, héritage dynamique vers les projets et stockage configurable sur un répertoire local ou un partage réseau commun entre collègues.
  2. **L'Assemblage Ultra-Fluide, le Positionnement et le Démontage** : positionnement sans friction par connecteurs magnétiques en 2 clics, cotes aux bords persistantes et modifiables à tout moment, alignement sur une ligne, symétrie/miroir, Gizmo 3D planaire, démontage/libération de contraintes et vue éclatée.
  3. **L'Usinage Ciblé (Perçages & Empreintes) et les Exports** : perçage rapide sur face plane, découpe automatique d'empreintes de composants, contrôle de collisions et exports complets (**STEP AP214** hiérarchisé pour réouverture dans d'autres logiciels CAO, **SVG** calibré en mm pour Microsoft Visio, **DXF**, **3MF/STL/GLB**, **PNG**, **BOM CSV** et **Pack & Go `.sasmz`**).

## Stack Technique et Contraintes d'Architecture
1. **Langage et Moteur CAO (Pile allégée)** :
   - **Python 3.11+** couplé directement à **OpenCASCADE via `OCP` nu** et **VTK** (`vtk`) pour le rendu 3D. N'installe pas `cadquery` complet afin d'éviter d'embarquer des bibliothèques scientifiques lourdes et des conflits de DLL (Intel TBB / OpenMP) lors du packaging Windows.
   - **Interface Graphique (GUI)** : `PySide6` intégrant un viewport `VTK` (`QVTKRenderWindowInteractor`) fluide (objectif 60 FPS sur des assemblages courants), permettant l'affichage des couleurs par face/solide, les modes *Ombré + Arêtes / Filaire / Rayons X*, la surbrillance au survol, le Gizmo 3D, les lignes de cotes interactives persistantes, le plan de coupe dynamique et l'export PNG avec canal alpha.
2. **Exécutable Portable (`SnapBox.exe`, Sans Installation) & Configuration** :
   - Le logiciel final doit être compilé via **PyInstaller** (mode `--onedir` propre générant `SnapBox.exe` avec toutes les DLL regroupées au pied de l'exécutable ou dans un sous-dossier interne dédié) pour fonctionner sur n'importe quel poste Windows 10/11 sans Python préinstallé ni droits administrateur.
   - Chemins relatifs stricts : le fichier `settings.json` est stocké à la racine de l'application (`get_app_root() / "settings.json"`). Les ressources embarquées (`./assets/palettes/`, `./assets/standards/`) sont résolues par rapport à `get_app_root()`, tandis que le répertoire de la bibliothèque de composants (`get_library_dir()`) pointe par défaut vers `get_app_root() / "lib"` mais peut être redéfini vers n'importe quel dossier local ou partage réseau (`\\serveur\...`, `Z:\...`).
3. **Architecture Modulaire & Performances** :
   - Sépare strictement le **moteur géométrique (`src/core/`)** de l'**interface graphique (`src/ui/`)**.
   - **Instanciation mémoire partagée** : Les instances non usinées d'un même composant partagent la même géométrie B-Rep de base (via `TopLoc_Location`) et le même `vtkPolyData` dans VTK (uniquement un `vtkActor` de surface et un d'arêtes par instance, jamais un par sous-pièce ou par face), garantissant une faible empreinte RAM et une fluidité élevée. Une copie B-Rep dédiée n'est créée que lorsqu'une instance subit une opération d'usinage (perçage/découpe) ; seuls les solides touchés sont alors recoupés et remaillés (`geo.cut_bodies`, `meshing.patch_mesh`).
   - **60 images par seconde** (`src/render/scene.py`) : niveaux de détail selon la taille à l'écran, budget de triangles pendant un mouvement, pièces identiques dessinées en un appel (`vtkGlyph3DMapper`), rendus regroupés (`request_render`, une image par 16 ms au plus), sélection par lancer de rayon dans le repère de chaque pièce. Rien de lourd pendant un geste : ni maillage, ni `sync`.
   - **Jamais « Ne répond pas »** : OCP garde le verrou de Python pendant ses calculs ; un calcul long (projection 2D, export, image) part dans le processus séparé `SnapBox.exe --worker` (`src/core/worker.py`, tâches dans `src/core/tasks.py`), piloté par un `Job` (`QThread`, `src/ui/background.py`) avec barre de progression et *Annuler*. Un plantage du processus devient un message ; le fichier est écrit sous un nom temporaire puis renommé.
   - Toutes les actions doivent passer par des commandes/fonctions Python claires et découplées de l'UI (pattern Command/Controller) pour assurer l'historique `Ctrl+Z` / `Ctrl+Y`.
4. **Stabilité (aucune fermeture brutale)** :
   - Tout gestionnaire d'événement souris/clavier du viewport, tout slot de l'inspecteur ou de l'arborescence et tout booléen OCC est protégé : `crashlog.guarded("contexte")` ou `try … except Exception` + `crashlog.log_exception`. L'erreur va dans `crash.log` et dans un message discret de la barre d'état (`controller.alert`), jamais dans une boîte modale ni dans une fermeture.
   - Une commande qui échoue restaure l'état précédent (pile d'historique) ; une forme nulle ou vide n'atteint jamais `BRepAlgoAPI_*` (`geo.safe_cut`, `geo.safe_common`).
   - Un widget n'est jamais reconstruit ni détruit depuis son propre signal : rafraîchissement différé (`schedule_refresh`, `_later`).
   - Toute correction de plantage s'accompagne d'un scénario dans `tests/test_ui_stability.py` (vrais événements Qt, sous-processus, socle `tests/gui_harness.py`).

## Ergonomie et Organisation de l'IHM de SnapBox (4 Zones)
1. **Barres d'outils modulaires** (`TOOLBARS` dans `src/ui/main_window.py`) :
   - Six `QToolBar` indépendantes, déplaçables, ancrables sur les quatre bords, flottantes et masquables : *Fichier & Projet*, *Bibliothèque & Générateurs*, *Assemblage & Aimantation*, *Alignement Direct*, *Usinage & Mesure*, *Affichage, Coupe & Exports*. Une commande = un clic : ni ruban, ni menu déroulant imbriqué.
   - Disposition mémorisée dans `settings.json` (`saveState` / `restoreState`, `LAYOUT_VERSION` à augmenter si les barres changent). Libellés masqués automatiquement quand la fenêtre est trop étroite : aucune icône ne doit disparaître à 1100 px.
   - Icônes SVG en couleur (`src/ui/icons.py`, une famille par métier) : bleu acier = pièces, or = aimants et connecteurs, vert = groupes, cuivre = visserie, rouge = usinage, cyan = cotes et mesures. Même code couleur dans l'arborescence.
   - Accès direct aux modes principaux : *Projet (Nouveau / Ouvrir / Sauvegarder / Pack & Go)*, *Ouvrir Bibliothèque*, *Visserie & Platines/Rails DIN*, *Retour / Quitter l'outil*, *Déplacer / Transformer (`T`)*, *Aimant (2 clics)*, *Trou sur trou (`Maj+H`)*, *Bord sur bord (`Maj+B`)*, *Règle & Cotes aux bords*, *Aligner / Centrer / Miroir*, *Dupliquer / Réseau linéaire*, *Démontage / Vue éclatée*, *Perçage / Empreinte*, *Mesurer (Pied à coulisse)*, *Coupe dynamique & Modes d'affichage*, *Couleurs / MatLib*, *Vérifier Collisions*, *Exporter (STEP / 3MF-STL / PNG / BOM)*, *Export 2D SVG / DXF (`Ctrl+Maj+E`)*, *Annuler / Rétablir*, et *Paramètres Généraux (`Ctrl+,`)*.
2. **Panneau Gauche : Arborescence d'Assemblage (Scene Tree)** :
   - Liste hiérarchique de toutes les pièces présentes dans la scène, avec support des **Sous-assemblages / Groupes rigides** (ex. regrouper une carte PCB + ses entretoises + ses vis pour les déplacer, dupliquer ou masquer d'un bloc) et regroupement optionnel de la visserie.
   - Cases à cocher / icône œil pour masquer/afficher rapidement un composant ou un sous-assemblage.
   - **STEP composés** : dossier « Sous-éléments » dépliable (pièces et solides du fichier d'origine, noms et couleurs compris), créé à l'ouverture seulement ; masquer un sous-corps dans une instance (`SetBodiesVisible`) ou figer le composant en un bloc (`SetBlock`).
   - Sous-éléments dépliables sous chaque pièce usinée affichant l'historique non destructif de ses opérations (perçages, découpes d'empreintes) afin de pouvoir les éditer ou les supprimer.
   - Menu contextuel (clic droit) incluant *"Grouper en sous-assemblage (`Ctrl+G`)"*, *"Dissocier (`Ctrl+Shift+G`)"*, *"Libérer / Détacher les contraintes (Démontage)"*, *"Dupliquer (`Ctrl+D`)"*, *"Symétrie / Miroir..."*, *"Répétition linéaire..."* et *"Exporter cette pièce usinée (STEP / IGES / BREP / 3MF / STL)..."*.
   - Indicateur visuel distinguant les pièces importées localement, les instances héritées de la bibliothèque, les pièces générées et la visserie paramétrique.
3. **Zone Centrale : Viewport 3D Interactif** :
   - Navigation fluide à la souris (orbite, pan, zoom centré sur le curseur) selon le **profil de navigation** choisi, et raccourcis clavier standards (`1` Face, `2` Arrière, `3` Gauche, `4` Droite, `5` Dessus, `6` Dessous, `0` Isométrique, `F` Centrer).
   - **ViewCube façon FreeCAD** en haut à droite : faces nommées (AVANT, ARRIÈRE, GAUCHE, DROITE, DESSUS, DESSOUS), arêtes et coins cliquables, flèches de rotation à 90° et maison (isométrique). Petit trièdre X/Y/Z en bas à gauche.
   - **Gestes combinés** (`src/ui/navigation.py`, commun à la vue et à l'éditeur de composants) : molette enfoncée = panoramique dès le premier pixel, molette + clic droit (dans n'importe quel ordre) = orbite immédiate, sans seuil, sans sélection 3D ni survol pendant le geste, sans menu au relâchement.
   - **Profondeur de la caméra** : `frame_depth` avant chaque rendu. En projection parallèle, une caméra restée dans la matière tronque le modèle en diagonale.
   - **Clic droit bref** (≤ 4 px) : menu contextuel, ou sortie de l'outil actif. **Glissement droit** : navigation seulement, jamais de menu ni de sortie d'outil.
   - **Mini-barre de l'outil actif** (HUD) : nom, étape en cours, options de l'outil et flèche « Retour / Quitter l'outil » toujours visible. `Échap` fait la même chose.
   - **Gizmo 3D interactif** sur la sélection (3 flèches d'axes, 3 poignées carrées de glissement planaire sur une paroi et 3 arcs de rotation avec saisie clavier directe à la volée).
   - **Règles & Cotes aux bords persistantes en surimpression** : Dès qu'on sélectionne ou déplace un composant posé sur une paroi, réaffichage automatique de ses distances en mm par rapport aux bords de référence, modifiables à tout moment d'un simple clic sur la valeur.
   - **Plan de coupe dynamique (Section View)** et **Curseur de Vue Éclatée (Exploded View)** : Panneau flottant discret permettant d'activer/déplacer un plan de coupe (X, Y ou Z) ou d'écarter temporairement les pièces assemblées pour inspecter ou sélectionner un composant interne.
4. **Panneau Droit : Inspecteur de Propriétés Contextuel** :
   - Se met à jour dynamiquement selon l'objet sélectionné dans la vue 3D ou dans l'arborescence :
     - **Informations & Métadonnées** : Nom, Référence, Fabricant, Fournisseur, bouton cliquable pour ouvrir l'URL produit dans le navigateur, dimensions (Bounding Box), masse calculée (selon densité MatLib). Si c'est un élément de visserie ou une pièce paramétrique : sélecteurs rapides pour changer le diamètre (`M2` à `M10`), la longueur ou les dimensions à la volée.
     - **Positionnement, Cotes aux Bords & Démontage** : Coordonnées X/Y/Z, rotations, **champs éditables en permanence des cotes aux bords de la paroi support** (avec sélecteur *Centre* / *Bord extérieur* et inversion du bord de référence Gauche/Droite ou Haut/Bas), liste des contraintes actives avec bouton **Détacher / Libérer** sur chacune pour démonter ou repositionner librement la pièce.
     - **Actions rapides contextuelles** : Bouton *"Percer l'empreinte sur la paroi support"*, *"Percer le trou de passage / taraudage"* (pour une vis), *"Éditer le modèle maître dans la bibliothèque"*, *"Personnaliser les couleurs"*, ou *"Exporter la pièce modifiée (STEP)"*.

## Fonctionnalités Clés à Implémenter

### 1. Menu Paramètres Généraux (`Ctrl+,`) & Bibliothèque Partagée sur Réseau (`settings.json`)
- Fenêtre de configuration organisée en onglets clairs et sauvegardée dans `settings.json` (versionné avec `"schema_version": 1`) :
  1. **Onglet Bibliothèque & Chemins Réseau** :
     - **Répertoire de la bibliothèque de composants** : Affiche le chemin actif (par défaut `./lib/`), modifiable via un sélecteur de dossier ou saisie directe d'un chemin réseau UNC (`\\serveur\CAO\SnapBox_Lib\`) ou lecteur mappé (`Z:\...`) pour partager une bibliothèque commune entre plusieurs collègues.
     - Boutons rapides : *Parcourir...*, *Tester l'accès / Synchroniser maintenant*, *Réinitialiser par défaut (`./lib/`)*.
     - **Formes de découpe partagées** : sous-dossier `shapes/` de la bibliothèque active (fichiers `.sshp`), même protection (lecture seule, écriture atomique, bouton *Actualiser*).
     - **Protection collaborative** : Case à cocher *"Ouvrir la bibliothèque réseau en lecture seule"* (évite la modification accidentelle des composants validés par l'équipe), écriture atomique des `.scmp` (écriture d'un fichier `.tmp` puis remplacement atomique `os.replace` pour éviter toute corruption lors d'accès simultanés sur le réseau) et repli gracieux avec notification si le partage réseau est temporairement indisponible.
     - **Dossiers par défaut** : Répertoire par défaut des projets (`.sasm`) et répertoire par défaut des exports.
  2. **Onglet Assemblage, Grille & Aimantation** :
     - Pas magnétiques par défaut du Gizmo (translation `0,5 mm` / `1 mm` / `5 mm`, rotation `15°` / `45°` / `90°`).
     - Mode de cotation aux bords par défaut lors de la pose d'un composant (*Centre du composant* ou *Bord extérieur*).
     - Rayon de détection magnétique des Mate Connectors (en pixels).
  3. **Onglet Navigation 3D & Affichage** :
     - **Profil de navigation souris** : *FreeCAD* (défaut : clic gauche = sélection seule, glissement droit = orbite, milieu = panoramique), *SolidWorks* (milieu = orbite, `Ctrl`+milieu = panoramique), *Fusion 360* (milieu = panoramique, `Maj`+milieu = orbite), *SnapBox Classique* (glissement gauche dans le vide ou droit = orbite, milieu = panoramique). L'ancienne valeur `snapbox` de `settings.json` est migrée vers *FreeCAD*. Inversion du sens du zoom molette, thème d'arrière-plan du viewport (Dégradé clair / Sombre / Blanc studio), finesse de tessellation viewport (`linear_deflection`), affichage automatique des zones *Keep-Out*.
  4. **Onglet Fabrication, Métiers & Sauvegarde** :
     - Jeu radial par défaut lors de la découpe d'empreinte d'un composant (`0,2 mm` par défaut), matière/couleur par défaut de la visserie (ex. Inox A2) et des platines (ex. Aluminium brut), intervalle de sauvegarde automatique des projets (`auto-save` en minutes) et nombre maximal d'étapes `Ctrl+Z`.

### 2. Formats Versionnés : Composant Compilé (`*.scmp`) et Projet (`*.sasm` / `*.sasmz`)
Chaque fichier JSON embarqué doit inclure un champ `"schema_version": 1` et une couche de migration ascendante pour préserver la rétrocompatibilité lors des futures évolutions de SnapBox.
- **Composant de Bibliothèque (`.scmp`)** : Archive ZIP structurée contenant la géométrie B-Rep OpenCASCADE immuable (`.brep`), `manifest.json` (`"schema_version": 1`), une miniature PNG et le maillage d'affichage précalculé (`mesh.json` + tampons binaires, couleurs par triangle : ouverture sans retriangulation ; absent ou illisible, il est recalculé), stockée dans le répertoire de bibliothèque configuré (`get_library_dir()`), encapsulant :
  - **Géométrie exacte B-Rep** : Avec identifiant unique `component_uuid` et repère local recalé.
  - **Métadonnées métier** : Nom, Référence interne, Catégorie, Fabricant / Vendeur, Fournisseur, URL directe, Dimensions d'encombrement en mm, Matériau / Densité (`g/cm³`).
  - **Couleurs et Matériaux par face / corps** : Carte des couleurs appliquées sur les faces/solides du composant (indexation déterministe sur le `.brep` immuable).
  - **Points d'aimantation (Snap Anchors) et Axes prédéfinis** : Repères locaux (origine, normale de plaquage, axe de vissage/insertion) enregistrés directement dans le composant.
  - **Contour d'empreinte (Cutout Profile)** : Profil 2D optionnel associé au composant pour percer automatiquement la paroi support lors de l'assemblage.
  - **Volume d'encombrement / dégagement (Keep-Out Zone)** : Volume optionnel définissant l'espace de réserve nécessaire autour/derrière le composant (ex. rayon de courbure des câbles, débattement mécanique), affichable en filaire translucide et pris en compte lors du contrôle de collisions.
- **Forme partagée (`.sshp`)** : JSON (`"schema_version": 1`, unités mm) dans `<bibliothèque>/shapes/` : contour principal fermé (`outline`), perçages annexes (`holes`), point d'accroche (`anchor`) et métadonnées (catégorie, référence, fabricant, notes, dates). Logique sans Qt dans `src/core/shape_library.py` (`library.shapes`). Une forme posée est recopiée dans l'opération ou le `.scmp` : la modifier ou la supprimer ne change pas l'existant.
- **Fichier Projet d'Assemblage (`.sasm`) et Archive Autonome (`.sasmz`)** :
  - `.sasm` : Fichier JSON léger (`"schema_version": 1`) référençant les `component_uuid` de la bibliothèque active, la hiérarchie des sous-assemblages, les paramètres des éléments générés, leurs matrices de transformation 3D, **leurs relations de positionnement et cotes aux bords persistantes** (pour permettre leur ré-édition à tout moment à la réouverture du projet), leurs éventuelles surcharges locales de couleur et l'historique géométrique des opérations d'usinage.
  - `.sasmz` (*Pack & Go*) : Archive ZIP autonome embarquant le `.sasm` et une copie des `.scmp` référencés pour partager un projet SnapBox complet d'un poste à l'autre.

### 3. Gestionnaire et Éditeur de Bibliothèque Dédié (Workflow inspiré de Proteus ISIS)
- **Fenêtre / Vue dédiée "Bibliothèque de Composants"** (séparée de l'assemblage principal) :
  - **Indicateur de source & Actualisation réseau** : Affiche le chemin de la bibliothèque active (local ou réseau) avec un bouton **Actualiser (`F5`)** pour recharger instantanément les composants créés ou modifiés par d'autres collègues.
  - **Import STEP avec normalisation forcée en millimètres** : À chaque import d'un `.step` / `.stp`, forcer l'unité cible OpenCASCADE en millimètres (`MM`) afin de convertir automatiquement les fichiers fournisseurs encodés en mètres ou en pouces.
  - **Sous-pièces d'un STEP composé** (`src/core/bodies.py`, onglet « Sous-pièces ») : arborescence XCAF complète (noms, couleurs, positions hiérarchiques). Choisir un corps dans la liste ou en cliquant une de ses faces pour le masquer, l'isoler, le recolorer, le renommer, le supprimer (avant la première compilation seulement : la géométrie d'un modèle maître est immuable) ou le cocher « Empreinte » : le contour de découpe est alors calculé sur ces corps (`src/core/footprint.py`). Le tout est enregistré dans `manifest.json` (`bodies`).
  - **Maillage** : normales lues sur la surface exacte, sens vérifié solide par solide, surfaces isolées harmonisées par `vtkPolyDataNormals` ; une position en miroir ne doit jamais retourner les faces.
  - **Recalage d'origine et d'axes** : Outil visuel dans l'éditeur isolé permettant de redéfinir le repère local `(0, 0, 0)` et l'orientation des axes (ex. *"Aligner l'axe Z sur la normale de cette face et centrer l'origine sur la base"*) avant de compiler le composant.
  - **Édition complète et compilation** : Renseignement des métadonnées, recoloration des faces/pièces (outil style FreeCAD / MatLib avec palette rapide Aluminium, Inox, Laiton, Plastique noir mat, PCB vert, LED, etc. + sélecteur RVB/opacité/densité), placement visuel des points d'aimantation, définition de l'empreinte de découpe et de la zone Keep-Out optionnelle, puis compilation atomique en `.scmp` dans le répertoire de bibliothèque actif.
  - **Recherche et Insertion** : Filtrage instantané par nom, catégorie, vendeur ou fournisseur, aperçu 3D et miniature. Un **double-clic** ou un glisser-déposer insère immédiatement le composant dans la scène 3D et l'arborescence d'assemblage.
  - **Composants d'exemple pré-compilés** : Génère automatiquement au premier lancement (si `./lib/` est vide) 2 ou 3 composants `.scmp` de démonstration prêts à l'emploi (ex. *Connecteur RJ45 panneau*, *Entretoise M3x10*, *Carte contrôleur 60x40 mm*) afin que l'utilisateur puisse tester l'assemblage immédiatement.

### 4. Module Visserie & Pièces Simples Paramétriques (Fasteners, Platines, Rails DIN)
- **Générateur B-Rep à la volée** piloté par des tables de normes JSON embarquées (`assets/standards/fasteners_iso.json`) :
  - **Visserie métrique (`M2`, `M2.5`, `M3`, `M4`, `M5`, `M6`, `M8`, `M10`)** : Vis CHC (ISO 4762), FHC (ISO 10642), tête bombée (ISO 7380), tête hexagonale (ISO 4017), écrous hexagonaux (ISO 4032), écrous freins Nylstop (ISO 7040), rondelles plates (ISO 7089), rondelles grower, et entretoises hexagonales/cylindriques (mâle-femelle ou femelle-femelle).
  - **Pièces mécaniques rapides** : Générateur instantané de **platines / façades rectangulaires** (largeur, hauteur, épaisseur, congés aux coins, matériau) et de **rails DIN symétriques 35 mm (EN 60715)** (TH35-7,5 et TH35-15 : 35 mm hors tout, 27 mm entre les ailes, épaisseur 1,0 / 1,5 mm, rayons de pliage 0,8 / 1,0 mm, oblongs 6,2 × 18 au pas de 25 mm) coupés à la longueur paramétrée, directement utilisables comme supports d'assemblage et d'usinage.
- **Intégration intelligente** :
  - Chaque élément généré possède automatiquement ses points d'aimantation (axe central, plan d'appui).
  - Option de **perçage automatique associé** pour la visserie : trou de passage (jeu standard ISO 273) ou pré-trou de taraudage dans les pièces traversées, avec lamage/fraisage optionnel.
  - Remontée automatique dans la nomenclature (BOM) avec désignation normalisée.

### 5. Système d'Héritage et Liaison Dynamique (Bibliothèque -> Assemblages)
- Lorsqu'un composant de la bibliothèque est inséré dans un assemblage, il conserve un **lien d'héritage** (`library_component_id`) vers sa définition maître dans la bibliothèque active (`get_library_dir()`).
- Éditer le composant maître dans la bibliothèque (modification des couleurs/matériaux, métadonnées, zone Keep-Out ou points d'aimantation) met automatiquement à jour toutes les instances liées dans les assemblages ouverts ou à la réouverture d'un projet `.sasm` (avec possibilité de surcharge locale ou de réinitialisation).

### 6. Assemblage Ultra-Fluide : Aimants, Règles aux Bords Modifiables à Tout Moment, Démontage et Manipulation
- **1. Système « Mate Connector » en 2 clics (façon Onshape)** :
  - Au survol de n'importe quelle géométrie B-Rep, détecte et affiche dynamiquement un repère magnétique sous le curseur (origine + normale + axe directeur) sur les centres de trous, centres de faces planes, milieux d'arêtes, sommets et `Snap Anchors` des `.scmp`.
  - Clic 1 sur un connecteur de la pièce mobile -> Clic 2 sur un connecteur de la pièce cible -> plaquage et alignement instantanés avec mini-barre flottante (HUD) proposant : **Inverser la normale (Flip)**, **Pivoter 90° (`R`)** et **Décalage (`mm`)**.
- **2. Règle & Cotes aux Bords Persistantes et Modifiables à Tout Moment** :
  - Dès qu'un composant est posé sur une face plane support, SnapBox enregistre sa relation avec le plan support et ses deux arêtes de référence perpendiculaires.
  - **À tout moment** (immédiatement lors de la pose ou plus tard en re-sélectionnant la pièce, même après réouverture du projet `.sasm`), les lignes de cote en mm entre la pièce et les bords de la paroi s'affichent dans le viewport et dans l'inspecteur droit.
  - Il suffit de cliquer sur la cote affichée à l'écran (ou dans l'inspecteur) pour saisir une nouvelle valeur (ex. `15.5` + `Entrée`), inverser le bord de référence (Gauche/Droite, Haut/Bas) ou basculer la mesure entre le **centre** et le **bord extérieur** du composant.
- **3. Boîte à Outils Complète de Positionnement et Manipulation** :
  - **Déplacer / Transformer (`T`)** : outil explicite (barre d'outils, menu contextuel), avec Gizmo et saisie numérique ΔX/ΔY/ΔZ et rotation. Un sous-assemblage ou une multi-sélection se déplace toujours d'un seul bloc rigide (`MoveBy`), sans modifier ses relations internes.
  - **Trou sur trou (`Maj+H`)** : clic sur un trou de la pièce mobile, puis sur un trou cible -> axes confondus (`AlignAxes`), avec *Inverser*, *Face contre face* et *Décalage*.
  - **Bord sur bord (`Maj+B`)** : clic sur un bord ou une face de la pièce mobile, puis sur la référence -> affleurement exact (`AlignPlanes`), avec décalage en mm.
  - **Gizmo 3D Planaire & Saisie Clavier Directe** : 3 flèches d'axes (`X`, `Y`, `Z`), 3 poignées carrées de glissement planaire (`XY`, `XZ`, `YZ` pour glisser sur une façade sans la décoller) et 3 arcs de rotation avec pas magnétique réglable et saisie numérique directe au clavier pendant le glissement.
  - **Aligner sur une ligne & Répartir** : Sur une multi-sélection (`Shift+Clic`), aligner en 1 clic les centres ou les bords (gauche/droite/haut/bas) sur une même ligne directrice, centrer sur une paroi ou répartir à intervalles égaux entre les deux extrémités.
  - **Symétrie / Miroir (Mirror)** : Dupliquer ou déplacer en miroir un composant ou un sous-assemblage par rapport au plan médian d'une paroi ou un axe de référence.
  - **Duplication rapide (`Ctrl+D`) et Réseau linéaire** : Duplication instantanée d'une pièce ou d'un sous-assemblage et répétition linéaire (nombre d'occurrences + pas en mm le long d'un axe ou d'une arête).
  - **Menu Flottant sous le Curseur (`S` ou `Espace`)** : Mini-palette contextuelle sous la souris regroupant les actions immédiates (*Aimant*, *Recoter aux bords*, *Aligner*, *Dupliquer*, *Libérer/Démonter*, *Percer l'empreinte*).
- **4. Démontage, Libération de Contraintes et Vue Éclatée** :
  - **Détacher / Libérer (`Démonter`)** : En 1 clic dans le menu contextuel ou l'inspecteur, supprime les contraintes d'aimantation ou de plaquage liées à une pièce pour la rendre à nouveau libre et la repositionner ailleurs sans avoir à la supprimer ni la réimporter.
  - **Dissociation de sous-assemblages (`Ctrl+Shift+G`)** : Éclate un groupe rigide en composants individuels modifiables séparément.
  - **Vue Éclatée Temporaire (Exploded View)** : Curseur dans la barre d'outils permettant d'écarter visuellement les pièces assemblées selon leurs normales de montage pour accéder facilement aux vis, entretoises ou composants internes, puis de revenir instantanément en position assemblée.
- **5. Mesure Rapide, Masse & Contrôle d'Interférences** :
  - **Pied à coulisse virtuel** : Sélection de deux entités affichant distance minimale, entraxe, diamètre de trou et deltas `ΔX, ΔY, ΔZ` en mm.
  - **Calcul Masse / Centre de Gravité & Collisions** : Masse totale (`g` / `kg`) et détection en deux passes (Bounding Box puis booléen exact `BRepAlgoAPI_Common`) surlignant en rouge les collisions solides et en orange les intrusions dans les zones Keep-Out.

### 7. Usinage Rapide Non Destructif : Perçages et Découpes Booléennes
- **Résilience Topologique (Anti-TNP)** : Chaque opération d'usinage (perçage cylindrique, trou normalisé M2..M10 avec lamage/fraisage, ou découpe d'empreinte) est enregistrée dans l'historique de la pièce par sa **définition géométrique intrinsèque** (repère plan local + origine 2D + profil/diamètre + profondeur), pas par un index de face volatil. Modifier ou supprimer une opération recalcule proprement le solide depuis la géométrie de base.
- **Atelier d'usinage visuel (`P`)** : jamais de dialogue bloquant. Clic sur une face plane -> caméra perpendiculaire à la paroi, autres pièces estompées, empreinte en aperçu direct sous le pointeur avec ses cotes aux bords.
  - Formes : trou (libre, passage, taraudage, lamage/fraisage), rectangle (congés), oblong, polygone régulier ou points libres, encoche de bord ou de coin. Profondeur débouchante ou borgne, répétition linéaire.
  - Les quatre arêtes de référence (Gauche, Droite, Haut, Bas) sont nommées et cliquables dans la vue et dans le panneau ; bascule **Centre de la découpe** / **Bord extérieur de la découpe**.
  - Cotes X et Y visibles pendant la pose **et** quand un usinage est sélectionné dans l'arborescence (`MachiningMode.peek`). Clic sur une cote : petit champ sous le curseur, l'empreinte suit la frappe, `Entrée` valide, `Échap` rétablit. Tester le clic avec `text_hit` : `vtkTextActor.GetBoundingBox` est relatif à la position du texte.
  - Point coté au choix (centre, bords ou coins de l'empreinte) et bord de référence au choix sur chaque axe. Le clic pose l'empreinte, les champs X/Y la recalent, *Valider* ou `Entrée` enregistre ; l'atelier reste ouvert pour la suivante.
  - Le panneau droit (`MachiningPanel`) reste entièrement lisible à 300 px de large : contenu défilant, boutons *Valider* / *Quitter* fixes en bas. Une opération existante se rouvre dans le même atelier.
  - La logique (repère, cotes, formes) est dans `src/core/workshop.py`, sans Qt.
- **Créateur d'empreinte / forme spécifique** (`src/ui/shape_creator.py`, géométrie dans `src/core/profile2d.py`, `contour_import.py`, `standard_shapes.py`) : ouvert depuis l'atelier et depuis l'éditeur de composants. Tracé sur grille (segments, arcs, congés, chanfreins, liste de coordonnées, fermeture automatique, aire), import DXF ou SVG 1:1, formes normalisées avec recherche (Sub-D 9/15/25, RJ45, USB-B, USB-C, IEC C14 / C20 à visser, porte-fusible 5 × 20, presse-étoupes PG 7 à PG 21 et M12 à M32 avec méplat optionnel, boutons et voyants Ø 16 / 22,5 / 30 avec ergot IEC 60947-5-1, LCD 16 × 2 / 20 × 4, OLED 0,96" / 1,3", XLR, SpeakON, BNC, SMA, trou en D, ventilateurs 40/60/80) et onglet *Partagées*.
  - **Point d'accroche** (centre, origine du tracé, coins, milieux de bords, sommet choisi) : c'est lui qui est posé sur la paroi. *Enregistrer la forme…* l'écrit en `.sshp` (nom déjà pris = remplacement annoncé) ; la liste `SharedShapesView` (`src/ui/shape_list.py`) la propose en un clic dans le panneau d'usinage, et *Formes partagées…* l'associe à un composant dans l'éditeur.
  - Les cotes des empreintes normalisées sont indicatives (notes « à vérifier sur la fiche technique ») : ne pas les présenter comme garanties.
  - Contour = liste de sommets `(x, y, bombement)`, toujours fermé ; enregistré dans l'opération (`shape = "path"`) ou dans l'empreinte du `.scmp`. L'axe y d'une opération est opposé à celui de la face : `to_features(..., mirror_y=True)`.
- **Découpe d'empreinte par composant** : Sélection d'un composant aimanté sur une paroi -> clic sur *"Percer l'empreinte"* -> soustraction booléenne automatique du profil de découpe du composant (avec jeu/tolérance paramétrable en mm) dans la paroi support.

### 8. Exports Complets du Projet et de Fabrication
Menu et Fenêtre d'Export unifiée permettant de récupérer l'intégralité du projet terminé ou une pièce spécifique dans tous les formats métiers :
1. **Export CAO 3D Standards : Tout le Projet ou Pièces Sélectionnées (`.step` AP214/AP203, `.iges`, `.brep`)** :
   - **Export complet de l'assemblage fini** : Construction d'une arborescence d'assemblage XCAF (`XCAFDoc_ShapeTool`) avec `STEPCAFControl_Writer` (protocole STEP AP214) afin que tout logiciel CAO externe (FreeCAD, SolidWorks, Fusion 360, Inventor, Creo) rouvre le projet SnapBox avec **chaque pièce et sous-assemblage distinct dans son arborescence**, ses coordonnées exactes, ses noms de composants, ses opérations d'usinage appliquées et ses couleurs par face/solide.
   - **Export de pièce isolée usinée** : Exportation d'une ou plusieurs pièces sélectionnées (ex. boîtier ou façade après perçages/empreintes) ou enregistrement direct dans la bibliothèque active.
2. **Export Vectoriel 2D SVG (Échelle 1:1 pour Microsoft Visio)** :
   - **Fenêtre Export 2D dédiée (`Ctrl+Maj+E`)**, légère et non modale, commune au SVG, au DXF et au PNG : pièces **et sous-pièces** à cocher (`ExportTree`, aussi dans la fenêtre *Exporter*), boutons d'orientation, aperçu calculé en arrière-plan (barre de progression, *Annuler*), dimensions L × H, options *arêtes cachées*, *axes*, *cotes*, *calques*, *Haute précision courbes exactes (plus lent)*, puis « Enregistrer en SVG (1:1 mm) », « Enregistrer en DXF » ou « Enregistrer en PNG ».
   - Clic droit sur une sous-pièce (arborescence ou vue 3D) : *Exporter uniquement cette sous-pièce (STEP / SVG / DXF / STL)…*. Le sous-ensemble exporté est un document réduit (`src/core/exporters/subset.py`) : mêmes positions, usinages et couleurs.
   - Sélection de la vue : Vues orthographiques standards (*Face Avant*, *Face Arrière*, *Dessus*, *Dessous*, *Gauche*, *Droite*), *Vue Isométrique*, *Vue Caméra actuelle*, ou *Face sélectionnée* (pour le plan d'usinage d'une paroi).
   - Projection orthogonale par défaut sur le maillage (`HLRBRep_PolyAlgo`, flèche 0,05 mm) : cercles, arcs et droites sont reconnus et écrits exacts, les solides entièrement masqués sont écartés quand les arêtes cachées sont désactivées (`occlusion.py`). Option exacte `HLRBRep_Algo`, jusqu'à cent fois plus lente sur un modèle fournisseur.
   - Dimensions physiques exactes en millimètres (`width="...mm" height="...mm"` et `viewBox` en mm) pour une insertion à l'échelle 1:1 sans déformation dans Visio.
   - Structuration en groupes SVG (`<g id="contours">`, `<g id="percages">`, `<g id="axes">`, `<g id="aretes_cachees">`, `<g id="cotes">`) pour une conversion propre en formes Visio. Aucun trait en double : une arête cachée sous une arête visible n'est pas tracée.
   - Options activables : affichage des arêtes cachées en pointillés, croix d'axes sur les perçages, cotations automatiques.
3. **Export 2D Fabrication CNC / Découpe Laser (`.dxf`)** :
   - Export des projections orthogonales ou d'une face usinée au format **DXF R2000** à l'échelle 1:1 en mm, avec calques séparés (`CONTOURS`, `PERCAGES`, `AXES`) et primitives propres (`LINE`, `CIRCLE`, `ARC`).
4. **Exports Maillage 3D : Impression 3D & Visualisation (`.3mf`, `.stl`, `.glb`)** :
   - **3MF (`.3mf`)** : Export multi-corps conservant les unités en mm et les couleurs appliquées pour les slicers d'impression 3D modernes.
   - **STL binaire (`.stl`)** : Export global de l'assemblage ou **export par lot (un fichier `.stl` par pièce)** avec flèche de maillage (`linear_deflection`) paramétrable.
   - **glTF / GLB (`.glb`)** : Export 3D léger avec couleurs/matériaux pour visualiser instantanément l'assemblage fini dans la Visionneuse 3D de Windows.
5. **Format Image PNG Haute Résolution & Nomenclature BOM (`.csv`)** :
   - **PNG** : 1280 × 720, 1920 × 1080, 2560 × 1440, 3840 × 2160 ou taille libre ; style *Ombré + Arêtes (3D)* (rendu hors écran dans le processus de calcul) ou *Dessin technique vectoriel lissé (2D)* ; fond transparent (alpha) ou blanc uni.
   - **BOM (`.csv`)** : Liste agrégée des composants, pièces générées et éléments de visserie utilisés (Quantité, Nom/Désignation normalisée, Référence, Fabricant, Fournisseur, URL, Masse unitaire/totale).
