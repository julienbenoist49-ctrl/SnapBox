---
name: cad-ui-ux
description: Ergonomie d'interface CAO d'assemblage sous PySide6 et VTK pour SnapBox : Paramètres généraux & bibliothèque réseau, Mate Connectors en 2 clics, cotes aux bords persistantes et ré-éditables à tout moment, démontage/vue éclatée, alignement sur ligne, symétrie/miroir, Gizmo 3D planaire et bibliothèque façon Proteus ISIS.
---

# Directives Ergonomie & IHM CAO d'Assemblage (SnapBox)

1. **Périmètre UX strict (Outil d'assemblage, pas un modeleur)** :
   - N'ajoute aucun outil d'esquisse 2D ou d'extrusion libre. Toute l'interface de SnapBox est optimisée pour poser des composants, les aimanter, les aligner, les coter par rapport aux bords d'une plaque (avec ré-édition possible à tout moment), les démonter/repositionner librement et percer des trous/empreintes.

2. **Organisation en 4 zones + Paramètres Généraux (`Ctrl+,`)** :
   - **Haut** : Barre d'outils métier concise avec icônes vectorielles claires et info-bulles indiquant les raccourcis clavier, incluant l'accès direct aux **Paramètres Généraux (`Ctrl+,`)** (configuration du répertoire de bibliothèque local ou réseau partagé, pas magnétiques, préférences souris/affichage, dossiers par défaut, auto-save).
   - **Gauche** : `QTreeWidget` d'arborescence d'assemblage (visibilité par case à cocher/œil, support des sous-assemblages/groupes rigides, dossier regroupant la visserie, sous-nœuds des opérations d'usinage par pièce, menu contextuel clic droit avec démontage/dissociation).
   - **Centre** : Viewport `QVTKRenderWindowInteractor` avec fond dégradé doux, repère d'axes en bas à gauche, ViewCube interactif en haut à droite, Gizmo 3D planaire sur sélection, cotes interactives persistantes aux bords et panneau flottant de plan de coupe / vue éclatée.
   - **Droite** : Inspecteur de propriétés contextuel dynamique (`QStackedWidget` selon le type de sélection).

3. **Manipulation 3D Ultra-Fluide (Mate Connectors, Règle aux bords persistante, Démontage)** :
   - **Mate Connector en 2 clics** : Détection dynamique sous le curseur des centres de perçages, centres de faces planes, milieux d'arêtes, sommets et `Snap Anchors` des `.scmp`. Clic 1 (pièce mobile) -> Clic 2 (cible) -> alignement instantané avec mini-barre HUD (*Inverser*, *Pivoter 90° `R`*, *Décalage mm*).
   - **Règle & Cotes aux bords persistantes (modifiables à tout moment)** : Lorsqu'un composant est posé sur une face plane, stocke la référence au plan support et aux deux arêtes de référence. À chaque re-sélection ultérieure de la pièce, réaffiche les flèches de cote dans le viewport et les champs numériques dans l'inspecteur pour permettre de recoter la pièce à tout instant en mm (avec bascule *Centre* / *Bord extérieur* et inversion du bord de référence).
   - **Outils complets de positionnement** : Alignement multi-pièces sur une ligne (centres ou bords), centrage sur face, répartition uniforme, symétrie/miroir, duplication (`Ctrl+D`) et réseau linéaire.
   - **Démontage & Vue éclatée** : Action en 1 clic pour détacher/libérer les contraintes d'une pièce afin de la repositionner librement, dissociation des sous-assemblages (`Ctrl+Shift+G`) et curseur de vue éclatée temporaire.
   - **Gizmo 3D planaire + Menu flottant (`S` ou `Espace`)** : 3 flèches d'axes + 3 carrés de glissement planaire sur paroi + 3 arcs de rotation avec saisie clavier directe à la volée, et mini-palette contextuelle sous le curseur.

4. **Interaction 3D, Instancing et Raccourcis** :
   - Partage le même `vtkPolyData` et `vtkMapper` entre les instances identiques non usinées (`vtkActor` + `SetUserMatrix`) pour garantir la fluidité.
   - Zoom molette centré sous le curseur ; **double-clic sur une face plane** pour placer la caméra bien à plat face à la paroi avant un perçage.
   - Raccourcis standards : `1` Face, `2` Arrière, `3` Gauche, `4` Droite, `5` Dessus, `6` Dessous, `0` Isométrique, `F` Centrer, `R` Pivoter/Inverser en mode aimant, `X` Mode Rayons X, `S` Menu flottant curseur, `Ctrl+,` Paramètres généraux, `Ctrl+D` Dupliquer, `Ctrl+G` Grouper, `Ctrl+Shift+G` Dissocier, `Ctrl+Z` / `Ctrl+Y` Annuler/Rétablir.

5. **Découplage MVC / Command Pattern** :
   - Aucune logique géométrique `OCP` ne doit résider dans les widgets `PySide6`.
   - Toute modification du modèle passe par des objets `Command` exécutés via un gestionnaire d'historique centralisé (`CommandStack`).
