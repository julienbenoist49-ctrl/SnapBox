---
name: pyinstaller-packaging
description: Contraintes d'architecture Python portable sous Windows pour SnapBox.exe, gestion des chemins relatifs et de la bibliothèque réseau configurable (settings.json), prévention des conflits de DLL OpenCASCADE/VTK, configuration PyInstaller --onedir et GitHub Releases.
---

# Directives Architecture, Packaging Portable Windows & GitHub Release (SnapBox)

1. **Dépendances minimales et sans conflit** :
   - Utilise uniquement `OCP`, `PySide6`, `vtk` et la bibliothèque standard Python (`json`, `zipfile`, `xml.etree.ElementTree`, `struct`, `csv`, `uuid`, `pathlib`, `dataclasses`).
   - Implémente les exporteurs DXF, 3MF et GLB en Python standard à partir des géométries/triangulations `OCP` afin de n'ajouter aucune dépendance externe lourde (`cadquery`, `scipy`, `matplotlib`, `pandas`, `trimesh`) et d'éviter les conflits de DLL Intel TBB / OpenMP sous Windows.

2. **Résolution stricte des chemins relatifs & Bibliothèque Réseau Configurable** :
   - Centralise tous les accès fichiers dans un module `src/core/paths.py` et la configuration dans `src/core/settings.py` :
     - `get_app_root() -> Path` : retourne `Path(sys.executable).resolve().parent` si `getattr(sys, "frozen", False)` est vrai, sinon la racine du dépôt GitHub `snapbox`.
     - `get_settings_path() -> Path` : retourne `get_app_root() / "settings.json"`.
     - `get_library_dir() -> Path` : lit `library_path` depuis `settings.json` ; si vide ou relatif (`"./lib"`), le résout par rapport à `get_app_root()`, et s'il s'agit d'un chemin absolu ou UNC réseau (`\\serveur\partage\...`), l'utilise directement (avec repli vers `get_app_root() / "lib"` si inaccessible).
   - Tous les dossiers internes (`./assets/palettes/`, `./assets/standards/`) doivent être résolus relativement à `get_app_root()`.
   - Toute écriture dans la bibliothèque (`.scmp`) doit être atomique (écriture vers un fichier temporaire dans le même répertoire puis `os.replace`) afin de sécuriser le partage multi-utilisateurs sur réseau.

3. **Configuration PyInstaller (`--onedir` -> `SnapBox.exe`)** :
   - Maintiens un fichier `build/snapbox.spec` et un script `build/build_portable.py` produisant **un dossier et une archive par version** : `dist/SnapBox-<APP_VERSION>/SnapBox.exe` et `dist/SnapBox-<APP_VERSION>-win64-portable.zip` (dossier racine du zip : `SnapBox-<APP_VERSION>`). Fabrication, auto-test et archive dans `dist/.fabrication`, puis renommage en une fois.
   - Une version publiée n'est jamais réécrite : `check_version` arrête le build **avant** PyInstaller si le dossier ou le zip existe. `--replace` refait la version courante via `install()`, qui ne remplace que le programme (`_internal`, `SnapBox.exe`, `LISEZMOI.md`, `assets`).
   - Les dossiers des versions servent au quotidien : `find_user_data` retient celle dont `settings.json`, `lib/` ou `autosave/` a été écrit en dernier (anciens `dist/SnapBox` et `dist/nouveau/SnapBox` compris), et `carry_user_data` **copie** ces données dans la nouvelle (la bibliothèque de l'utilisateur remplace les exemples). La source n'est jamais modifiée ; l'archive est faite avant la copie, donc vierge.
   - SnapBox ouvert : ne jamais le fermer d'autorité. Détecter l'application ouverte en ouvrant `SnapBox.exe` en écriture (`is_running`) : Windows laisse renommer un `.exe` lancé et un dossier de DLL chargées, un renommage réussi ne prouve donc rien. Couvert par `tests/test_build_portable.py`.
   - Processus de calcul : `SnapBox.exe --worker` relance le même exécutable (traité dans `src/main.py` avant tout import de Qt) ; vérifier après chaque build que l'auto-test passe par la fenêtre Export 2D, qui l'utilise. `multiprocessing.connection` vient de la bibliothèque standard, sans hook particulier.
   - Utilise `collect_dynamic_libs("OCP")` et `collect_submodules("vtkmodules")` dans `build/snapbox.spec` pour embarquer proprement les bibliothèques natives OpenCASCADE et VTK dans le dossier de distribution sans nécessiter d'installation ni de droits administrateur sur le poste cible.
   - Configure `console=False` pour l'application finale tout en redirigeant les exceptions non gérées vers un fichier `crash.log` à côté de `SnapBox.exe` pour faciliter le diagnostic terrain.

4. **Automatisation GitHub Actions & GitHub Releases** :
   - Crée `.github/workflows/release.yml` déclenché sur tout push de tag `v*` (et `workflow_dispatch`) sur `windows-latest` :
     - Installe Python 3.11 et `requirements.txt`,
     - Exécute `pytest` pour valider le cœur CAO,
     - Exécute `python build/build_portable.py` pour générer `dist/SnapBox-<version>/SnapBox.exe` et l'archive `SnapBox-<version>-win64-portable.zip`,
     - Vérifie que le tag (`v0.3.0`) correspond à `APP_VERSION` : sinon l'archive attendue est absente et la publication s'arrête,
     - Publie automatiquement la **GitHub Release** correspondante via `softprops/action-gh-release@v2` (ou `gh release create`) avec l'archive de la version en pièce jointe.
