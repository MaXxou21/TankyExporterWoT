# Tanky Exporter WoT

Exporte les chars de World of Tanks vers Blender, puis remet la version modifiée dans le jeu avec tous ses fichiers XML.

## Démarrer

1. Lance `Tanky Exporter WoT.exe`. Depuis le code source, double-clique d'abord sur `compiler.bat` : il crée `dist\Tanky Exporter WoT\Tanky Exporter WoT.exe`. Pour déplacer l'application, déplace tout le dossier `Tanky Exporter WoT`, pas seulement l'exécutable.
2. Choisis un char, puis **Exporter vers Blender**.
3. Modifie-le dans Blender et enregistre.
4. Onglet **Blender vers WoT** : **Convertir et vérifier**, puis **Installer dans le jeu**.

Pour reprendre un char déjà modifié, pars de l'onglet **Mods vers Blender**. Les pièces ajoutées y sont séparées, pour les réutiliser sur un autre char.

L'aperçu sert aussi à créer l'icône du char pour le jeu, à prendre des captures sans fond, et à retrouver sur la texture l'endroit survolé. Les couleurs et l'image de fond se changent dans **Réglages**.

Blender doit être installé. Le guide complet, du débutant à l'avancé, est dans l'onglet **Aide** de l'application ou dans [Guide.html](wotexporter/web/aide.html).

## Envoyer l'application à un ami

Envoie seulement `dist\Tanky Exporter WoT.zip`. Il l'extrait (clic droit, **Extraire tout**) et lance `Tanky Exporter WoT.exe`. Python n'est pas nécessaire. N'envoie jamais le dossier `.venv` : il ne fonctionne que sur ton PC.

## Où sont mes fichiers ?

| Quoi | Où |
| --- | --- |
| Projets Blender | `Documents\Tanky Exporter WoT` (modifiable dans Réglages, y compris vers un autre disque). Si `Documents\WOT Exporter` existe déjà, il reste utilisé |
| Archives `.wotmod` | Dossier `mods` à côté des projets |
| Captures d'écran | Dossier `captures` à côté des projets |
| Réglages, sauvegardes, journal d'erreurs | `.wotexporter` dans ton dossier utilisateur |
| Mods installés | `res_mods\<version>` dans le dossier du jeu |

## Code

| Dossier ou fichier | Rôle |
| --- | --- |
| `wotexporter/gamefiles.py`, `bxml.py`, `primitives.py`, `model.py`, `textures.py` | Lecture et écriture des formats du jeu |
| `wotexporter/catalog.py` | Liste des chars, styles, modules et effets |
| `wotexporter/exporter.py`, `importer.py`, `blender_bridge.py` | Conversions vers Blender et retour |
| `wotexporter/mods.py` | Lecture des chars déjà modifiés (`res_mods`, `.wotmod`) |
| `wotexporter/split.py` | Séparation des pièces ajoutées par un mod |
| `wotexporter/icons.py` | Icônes du jeu et captures |
| `wotexporter/install.py` | Installation, sauvegarde, `.wotmod` |
| `wotexporter/server.py`, `web/` | Interface |
| `tests/` | `python -m pytest tests` |
| `compiler.bat` | Recrée l'exécutable et le ZIP (Python 3.12 64 bits requis) |

Non testé : l'affichage dans le jeu lancé, et les clients chinois et russe.

by MaXxou & DARKOLA 
