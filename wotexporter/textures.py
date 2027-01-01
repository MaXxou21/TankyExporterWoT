"""Textures : DDS du jeu -> PNG pour Blender, images modifiées -> DDS avec mipmaps.

Canaux WoT
  AM  : RVB couleur
  ANM : A = normale X, V = normale Y, R = transparence (alpha test)
  GMM : R = brillance, V = métal, B = masque de détail
  AO  : masque d'exclusion du camouflage et occlusion
"""
from __future__ import annotations

import io
import struct

import numpy as np
from PIL import Image

from .gamefiles import GameFiles

ROLES = {"diffuseMap": "AM", "normalMap": "ANM", "metallicGlossMap": "GMM", "excludeMaskAndAOMap": "AO"}


def hd_path(path: str) -> str:
    return path[:-4] + "_hd.dds" if path.lower().endswith(".dds") else path


def best_path(game: GameFiles, path: str, hd: bool = True) -> str | None:
    if hd and game.exists(hd_path(path)):
        return hd_path(path)
    return path if game.exists(path) else None


def decode(data: bytes) -> Image.Image:
    im = Image.open(io.BytesIO(data))
    im.load()
    return im


def dds_to_png(data: bytes) -> bytes:
    im = decode(data)
    if im.mode not in ("RGB", "RGBA", "L"):
        im = im.convert("RGBA")
    if im.mode == "RGBA" and im.getextrema()[3] == (255, 255):
        im = im.convert("RGB")
    out = io.BytesIO()
    im.save(out, "PNG", compress_level=1)
    return out.getvalue()


def darkened(mod: bytes, original: bytes) -> bool:
    """Texture de couleur identique à l'original mais assombrie : conversion sRGB appliquée à tort par un autre outil."""
    a, b = (np.asarray(decode(d).convert("RGB").resize((64, 64), Image.Resampling.BOX), float) for d in (mod, original))
    c = b / 255
    linear = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4) * 255
    return bool(np.abs(a - b).mean() > 8 and np.abs(a - linear).mean() < 5)


def _level(im: Image.Image, fmt: str) -> bytes:
    """Un niveau compressé, sans en-tête (l'encodeur exige des multiples de 4)."""
    w, h = im.size
    pw, ph = max(4, (w + 3) // 4 * 4), max(4, (h + 3) // 4 * 4)
    if (pw, ph) != (w, h):
        im = im.resize((pw, ph), Image.Resampling.NEAREST)
    out = io.BytesIO()
    im.save(out, "DDS", pixel_format=fmt)
    size = (pw // 4) * (ph // 4) * (8 if fmt == "DXT1" else 16)
    return out.getvalue()[-size:]


def encode_dds(im: Image.Image, fmt: str | None = None) -> bytes:
    """DDS DXT1/DXT5 avec chaîne complète de mipmaps, dimensions ramenées à des puissances de 2."""
    im = im.convert("RGBA")
    if fmt is None:
        fmt = "DXT1" if im.getextrema()[3][0] == 255 else "DXT5"
    w, h = (min(4096, max(4, 2 ** round(np.log2(max(1, s))))) for s in im.size)
    if (w, h) != im.size:
        im = im.resize((w, h), Image.Resampling.LANCZOS)
    levels, cur = [], im
    # La réduction se fait canal par canal : sans cela l'alpha (normale X) fausserait les autres canaux.
    while True:
        levels.append(_level(cur, fmt))
        if cur.size == (1, 1):
            break
        size = (max(1, cur.width // 2), max(1, cur.height // 2))
        cur = Image.merge("RGBA", [c.resize(size, Image.Resampling.BOX) for c in cur.split()])
    header = struct.pack("<4s7I44x", b"DDS ", 124, 0x000A1007, h, w, len(levels[0]), 0, len(levels))
    header += struct.pack("<2I4s5I", 32, 4, fmt.encode(), 0, 0, 0, 0, 0)
    header += struct.pack("<5I", 0x00401008, 0, 0, 0, 0)
    return header + b"".join(levels)


def _rgba(im: Image.Image, size=None) -> np.ndarray:
    im = im.convert("RGBA")
    if size and im.size != size:
        im = im.resize(size, Image.Resampling.LANCZOS)
    return np.asarray(im)


def make_am(base: Image.Image | None, colour) -> Image.Image:
    if base is not None:
        return base.convert("RGB")
    lin = np.clip(np.array(list(colour or (0.5, 0.5, 0.5))[:3], float), 0, 1)
    srgb = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * lin ** (1 / 2.4) - 0.055)
    return Image.new("RGB", (16, 16), tuple(int(round(c * 255)) for c in srgb))


def make_anm(normal: Image.Image | None, alpha: Image.Image | None = None) -> Image.Image:
    """Normale tangente classique (OpenGL, comme Blender) -> ANM."""
    if normal is None and alpha is None:
        return Image.new("RGBA", (16, 16), (255, 128, 0, 128))
    size = (normal or alpha).size
    out = np.zeros((size[1], size[0], 4), np.uint8)
    out[..., 0] = 255
    out[..., 1] = out[..., 3] = 128
    if normal is not None:
        n = _rgba(normal)
        out[..., 1], out[..., 3] = n[..., 1], n[..., 0]
    if alpha is not None:
        out[..., 0] = _rgba(alpha, size)[..., 3]
    return Image.fromarray(out, "RGBA")


def make_gmm(rough: Image.Image | None, metal: Image.Image | None, r: float, m: float, r_ch: int = 1, m_ch: int = 2) -> Image.Image:
    size = (rough or metal).size if (rough or metal) else (16, 16)
    out = np.zeros((size[1], size[0], 3), np.uint8)
    out[..., 0] = 255 - _rgba(rough, size)[..., r_ch] if rough else int(round((1 - r) * 255))
    out[..., 1] = _rgba(metal, size)[..., m_ch] if metal else int(round(m * 255))
    return Image.fromarray(out, "RGB")


def make_ao() -> Image.Image:
    """Aucune zone camouflable : même valeur que l'outillage ou les galets d'origine."""
    return Image.new("RGBA", (16, 16), (0, 0, 0, 0))
