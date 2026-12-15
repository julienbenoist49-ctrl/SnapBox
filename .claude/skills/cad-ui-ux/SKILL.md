---
name: cad-ui-ux
description: Ergonomie d'interface CAO d'assemblage sous PySide6 et VTK pour SnapBox : Paramètres généraux & bibliothèque réseau, Mate Connectors en 2 clics, cotes aux bords persistantes et ré-éditables à tout moment, démontage/vue éclatée, alignement sur ligne, symétrie/miroir, Gizmo 3D planaire et bibliothèque façon Proteus ISIS.
---

# Directives Ergonomie & IHM CAO d'Assemblage (SnapBox)

1. **Périmètre UX strict (Outil d'assemblage, pas un modeleur)** :
   - N'ajoute aucun outil d'extrusion libre ni de solveur d'esquisse. Le seul tracé 2D est le créateur d'empreinte : un contour fermé de *découpe*. Toute l'interface de SnapBox est optimisée pour poser des composants, les aimanter, les aligner, les coter par rapport aux bords d'une plaque (avec ré-édition possible à tout moment), les démonter/repositionner librement et percer des trous/empreintes.

2. **Organisation en 4 zones + Paramètres Généraux (`Ctrl+,`)** :
   - **Haut** : six barres d'outils indépendantes (`TOOLBARS`), déplaçables, flottantes, masquables, disposition mémorisée. Une commande = un clic, jamais de menu déroulant dans une barre. Icônes en couleur par métier (bleu acier pièces, or aimants, vert groupes, cuivre visserie, rouge usinage, cyan cotes), dessinées dans `icons.py` et lisibles à 16 px. Info-bulles avec le raccourci. Les libellés s'effacent quand la fenêtre est trop étroite : toutes les icônes doivent rester visibles à 1100 px.
   - **Gauche** : `QTreeWidget` d'arborescence d'assemblage (visibilité par case à cocher/œil, support des sous-assemblages/groupes rigides, dossier regroupant la visserie, sous-nœuds des opérations d'usinage par pièce, sous-éléments d'un STEP composé créés à l'ouverture du dossier, menu contextuel clic droit avec démontage/dissociation).
   - **Centre** : Viewport `QVTKRenderWindowInteractor` avec fond dégradé doux, petit trièdre X/Y/Z en bas à gauche, ViewCube façon FreeCAD en haut à droite (faces nommées, arêtes et coins cliquables, flèches 90°, maison), mini-barre de l'outil actif, Gizmo 3D planaire sur sélection, cotes interactives persistantes aux bords et panneau flottant de plan de coupe / vue éclatée.
   - **Droite** : Inspecteur de propriétés contextuel dynamique (`QStackedWidget` selon le type de sélection), remplacé par le panneau d'usinage tant que l'atelier est ouvert.
   - **Petits écrans** : la fenêtre doit tenir en 1100 × 700 et l'inspecteur rester entièrement lisible à 300 px (libellés courts, pas de texte tronqué, contenu défilant, boutons de validation fixes hors de la zone défilante).
   - **Champs numériques** : utiliser `NumberSpin` (accepte « . » et « , »). Ne pas donner de bordure QSS aux spin box ni aux listes : leurs flèches natives disparaissent.

3. **Manipulation 3D Ultra-Fluide (Mate Connectors, Règle aux bords persistante, Démontage)** :
   - **Mate Connector en 2 clics** : Détection dynamique sous le curseur des centres de perçages, centres de faces planes, milieux d'arêtes, sommets et `Snap Anchors` des `.scmp`. Clic 1 (pièce mobile) -> Clic 2 (cible) -> alignement instantané avec mini-barre HUD (*Inverser*, *Pivoter 90° `R`*, *Décalage mm*).
   - **Règle & Cotes aux bords persistantes (modifiables à tout moment)** : Lorsqu'un composant est posé sur une face plane, stocke la référence au plan support et aux deux arêtes de référence. À chaque re-sélection ultérieure de la pièce, réaffiche les flèches de cote dans le viewport et les champs numériques dans l'inspecteur pour permettre de recoter la pièce à tout instant en mm (avec bascule *Centre* / *Bord extérieur* et inversion du bord de référence).
   - **Déplacer / Transformer (`T`)**, **Trou sur trou (`Maj+H`)** et **Bord sur bord (`Maj+B`)** : outils explicites dans les barres d'outils et le menu contextuel, en 2 clics pour les alignements, avec options modifiables après coup dans la mini-barre (l'option remplace l'alignement : une seule annulation). Un groupe survolé, sélectionné ou déplacé l'est toujours d'un bloc.
   - **Quitter un outil** : flèche « Retour » dans la barre Assemblage et dans la mini-barre, `Échap`, ou clic droit bref. Ne jamais laisser un mode actif sans sortie visible.
   - **Atelier d'usinage (`P`)** : clic sur une face, aperçu direct de l'empreinte et de ses cotes, quatre arêtes de référence nommées et cliquables, bascule centre / bord extérieur, validation par `Entrée`. Aucun dialogue bloquant.
   - **Usinage sélectionné dans l'arborescence** : ses cotes restent affichées et modifiables d'un clic, la pièce garde sa couleur (la teinte de sélection masquerait les arêtes de référence). Un clic sur la pièce revient à elle.
   - **Surfaces cliquables en surimpression** : utiliser `text_hit` (`vtk_utils.py`). `vtkTextActor.GetBoundingBox` donne un rectangle relatif à la position de l'acteur ; un test doit cliquer la vraie position à l'écran.
   - **Outils complets de positionnement** : Alignement multi-pièces sur une ligne (centres ou bords), centrage sur face, répartition uniforme, symétrie/miroir, duplication (`Ctrl+D`) et réseau linéaire.
   - **Démontage & Vue éclatée** : Action en 1 clic pour détacher/libérer les contraintes d'une pièce afin de la repositionner librement, dissociation des sous-assemblages (`Ctrl+Shift+G`) et curseur de vue éclatée temporaire.
   - **Gizmo 3D planaire + Menu flottant (`S` ou `Espace`)** : 3 flèches d'axes + 3 carrés de glissement planaire sur paroi + 3 arcs de rotation avec saisie clavier directe à la volée, et mini-palette contextuelle sous le curseur. Une flèche pointée vers l'observateur ne prend pas les clics (elle cacherait la pièce).
   - **Snap & Slide (`G`, bouton à bascule de la barre Assemblage)** : zéro contrainte à saisir. Une pièce glissée à la souris suit le guide de ses **accroches cumulables** (cases à cocher dans l'éditeur de composant : face, trous, arêtes, rail DIN, baie 19") : face plane en 2D, rail DIN en 1D, baie 19" par crans de 1U. Sur une face, priorité **trou > arête > face** avec surbrillance verte de la cible (cercle du trou, arête) ; `Alt` maintenue ou la sous-option du bouton (flèche *Arêtes d'abord*) inverse la priorité. La visserie (trous seulement) saute de trou en trou et reste libre entre deux. Le bouton **Cotes** (`C`, à bascule) affiche pendant le geste les cotes X / Y aux bords du support, le décollement Z et l'écart à la voisine la plus proche ; son infobulle dit exactement cela. Juxtaposition bord contre bord à moins de 4 mm avec ligne verte, changement de côté passé le milieu d'une voisine, décrochage au-delà de 15 mm de traction. Le geste se termine par une seule commande (`SlidePlace`), `Échap` l'abandonne, et le résultat est une relation de pose avec ses cotes aux bords habituelles. Le dépôt depuis la bibliothèque montre un aperçu filaire et pose directement sur le guide. Bouton coupé : rien ne change par rapport au placement standard.

4. **Interaction 3D, Instancing et Raccourcis** :
   - Partage le même `vtkPolyData` et `vtkMapper` entre les instances identiques non usinées (`vtkActor` + `SetUserMatrix`) pour garantir la fluidité.
   - **Profils souris** (`src/ui/mouse_profiles.py`, Paramètres ▸ Navigation 3D) : FreeCAD par défaut, SolidWorks, Fusion 360, SnapBox Classique. Ne jamais coder un bouton en dur : passer par `gesture` et `CameraNavigator`.
   - **Gestes de caméra** : ni seuil, ni minuteur, ni sélection 3D. Molette = panoramique au premier pixel, molette + clic droit = orbite, dans les deux ordres, sans menu au relâchement. Appeler `frame_depth` avant chaque rendu. Toute nouvelle vue 3D réutilise `CameraNavigator`.
   - **Clic droit bref (≤ 4 px)** = menu contextuel ou sortie d'outil ; **glissement droit** = navigation, même si le pointeur revient à son point de départ.
   - Zoom molette centré sous le curseur ; **double-clic sur une face plane** pour placer la caméra bien à plat face à la paroi avant un perçage.
   - **Mesure (`Maj+M`)** : au survol, accroche jaune (cercle et croix de taille constante) aux sommets, centres de trous et milieux d'arêtes, sinon arête ou face surlignée ; clic sur une arête = longueur immédiate ; deux entités = distance (normale entre faces parallèles), ΔX / ΔY / ΔZ dans une étiquette 3D et dans le panneau de résultat.
   - **Éditeur de composant** : `Ctrl`/`Maj`+clic ajoute ou retire une face, *Tout sélectionner*, *Même couleur*, *Étendre par continuité* (angle réglable) ; couleur et opacité s'appliquent à toute la sélection. Ancres détectées à l'import : vertes (appui, clip rail DIN), bleues (trous, avec Ø) ; *Détecter les accroches* les recalcule sans toucher aux ancres de l'utilisateur.
   - **Démarrage** : écran de chargement avec version, vraie barre de progression et libellé de chaque étape ; fermé sur la fenêtre principale, jamais devant une boîte de dialogue.
   - Raccourcis standards : `1` Face, `2` Arrière, `3` Gauche, `4` Droite, `5` Dessus, `6` Dessous, `0` Isométrique, `F` Centrer, `R` Pivoter/Inverser en mode aimant, `X` Mode Rayons X, `S` Menu flottant curseur, `T` Déplacer, `G` Snap & Slide (`Alt` en glissant : arêtes d'abord), `C` Cotes en direct, `Maj+M` Mesurer, `M` Aimant, `Maj+H` Trou sur trou, `Maj+B` Bord sur bord, `P` Usinage, `Échap` Quitter l'outil, `Ctrl+Maj+E` Export 2D, `Ctrl+,` Paramètres généraux, `Ctrl+D` Dupliquer, `Ctrl+G` Grouper, `Ctrl+Shift+G` Dissocier, `Ctrl+Z` / `Ctrl+Y` Annuler/Rétablir.

5. **Découplage MVC / Command Pattern** :
   - Aucune logique géométrique `OCP` ne doit résider dans les widgets `PySide6`.
   - Toute modification du modèle passe par des objets `Command` exécutés via un gestionnaire d'historique centralisé (`CommandStack`).

6. **Robustesse des événements** :
   - Décorer chaque gestionnaire Qt (souris, clavier, slots) avec `crashlog.guarded("contexte")` : trace dans `crash.log`, message discret dans la barre d'état, application toujours utilisable.
   - Après une suppression, une annulation ou un changement d'outil, aucun geste, survol ni aperçu ne doit garder de référence à une pièce ou à un acteur disparu.
   - Ne pas reconstruire un panneau ou l'arborescence depuis le signal d'un de ses propres widgets : différer avec un minuteur à zéro.
   - Les surcouches Qt placées au-dessus du viewport VTK ont besoin de `Qt.WA_NativeWindow`.
   - Vérifier toute nouvelle interaction dans `tests/test_ui_stability.py` avec de vrais événements.

7. **Export 2D** :
   - Fenêtre légère, non modale et qui suit le projet : pièces et sous-pièces à cocher, orientation par boutons, aperçu du plan réel (celui qui sera écrit), dimensions L × H, options, enregistrement direct SVG ou DXF à l'échelle 1:1 et PNG (HD à 4K ou libre, 3D ombré ou dessin 2D, fond transparent ou blanc).
   - **Aucun recalcul automatique** quand une option change : l'aperçu est marqué périmé (bandeau, bouton *Générer l'aperçu* mis en avant, `F5`) ; le calcul part sur ce bouton ou à l'enregistrement. Seule l'ouverture de la fenêtre calcule d'emblée.
   - Image en *Vue caméra actuelle* : jamais coupée quel que soit le format (la caméra s'élargit) ; *Cadrer l'ensemble* recentre sur les pièces cochées avec 8 % de marge.
   - Tout calcul de plus de quelques dizaines de millisecondes passe par le processus de calcul (`Job`) : barre de progression, *Annuler* toujours actif, seul le dernier aperçu demandé compte, un enregistrement n'est jamais abandonné. La fenêtre s'ouvre tout de suite, même sur 300 pièces.
   - Les sous-pièces d'un composant ne sont créées dans l'arbre qu'à son ouverture : 300 composants composés en compteraient des milliers.

8. **Fluidité (60 images par seconde, aucun « Ne répond pas »)** :
   - Ne jamais appeler `renwin.Render()` directement depuis un événement : `request_render(moving=...)` regroupe les demandes. Pendant un geste, rien qui maille, reconstruise la scène (`sync`) ou interroge OCP ; les niveaux de détail se préparent par tranches à l'arrêt (`build_details`).
   - Le clic sur un composant composé sélectionne la pièce, un deuxième clic la sous-pièce sous le pointeur, un troisième revient à la pièce. Dans un test, cliquer loin du centre de la pièce sélectionnée : le Gizmo y prend les clics.
   - Vérifier toute optimisation avec `tests/test_performance.py` (vraie fenêtre, 320 composants composés).
   - Snap & Slide : les voisins sont lus en boîtes une fois par guide au début du geste ; une image de glissement reste sous 2 ms même avec des centaines de pièces (`tests/test_snapslide.py`).

9. **Formes partagées** :
   - Le créateur de formes enregistre en `.sshp` avec un point d'accroche visible (repère doré) ; liste à miniatures `SharedShapesView` réutilisée dans le créateur et le panneau d'usinage (un clic = outil prêt), bouton *Actualiser*, fichiers illisibles signalés sous la liste sans masquer les autres. Bibliothèque en lecture seule : *Enregistrer* grisé, la lecture reste possible.
