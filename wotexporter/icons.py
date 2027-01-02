"""Icônes de char du jeu et captures d'écran : contrôle des PNG reçus de l'aperçu et emplacement exact dans le jeu."""
from __future__ import annotations

import base64
import binascii
import io
import zipfile
from pathlib import Path

from PIL import Image

from .gamefiles import GameError, GameFiles

ROOT = "gui/maps/icons/vehicle/"
# taille -> (dossier, nom avec la nation : « ussr-R45_IS-7 » plutôt que « r45_is_7 »)
SIZES = {"420x307": ("420x307/", False), "380x304": ("x380x304/", False), "190x152": ("x190x152/", False), "120x96": ("x120x96/", False),
         "160x100": ("", True), "124x31": ("small/", True)}


def game_names(game: GameFiles) -> dict[str, str]:
    """Icônes présentes dans le jeu : chemin en minuscules -> chemin exact. L'interface n'est pas dans l'index général."""
    out = {}
    for p in sorted(Path(game.packages).glob("gui-*.pkg")):
        try:
            with zipfile.ZipFile(p) as z:
                out.update({n.lower(): n for n in z.namelist() if n.lower().startswith(ROOT) and n.lower().endswith(".png")})
        except (zipfile.BadZipFile, OSError):
            continue  # le nom habituel sera utilisé
    return out


def paths(tank: dict, names: dict[str, str]) -> dict[str, str]:
    """Chemin de chaque taille, avec la casse du fichier d'origine quand il existe."""
    out = {}
    for size, (folder, long) in SIZES.items():
        name = f"{tank['nation']}-{tank['tag']}" if long else tank["tag"].lower().replace("-", "_")
        rel = f"{ROOT}{folder}{name}.png"
        out[size] = names.get(rel.lower(), rel)
    return out


def png(data: str, size: str | None = None) -> bytes:
    """PNG envoyé par l'aperçu (base64), refusé s'il n'a pas le format attendu."""
    try:
        raw = base64.b64decode(data, validate=True)
        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            fmt, got = im.format, f"{im.width}x{im.height}"
    except (binascii.Error, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise GameError("Image illisible.") from exc
    if fmt != "PNG" or (size and got != size):
        raise GameError(f"Image inattendue : {fmt} {got}" + (f" au lieu de PNG {size}." if size else "."))
    return raw
