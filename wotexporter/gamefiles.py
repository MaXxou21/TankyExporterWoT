"""Accès en lecture seule aux fichiers du client (paquets .pkg, dossiers, res_mods).

Fonctionne pour World of Tanks (EU/NA/ASIA), le client chinois et Мир танков (Lesta) :
les trois partagent la même organisation. Rien n'est jamais écrit dans res/packages.
"""
from __future__ import annotations

import hashlib
import os
import pickle
import re
import struct
import threading
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import bxml

CACHE_VERSION = 3


class GameError(Exception):
    """Erreur compréhensible par l'utilisateur."""


def _index_pkg(path: str) -> list[tuple[str, int, int, int, int]]:
    with zipfile.ZipFile(path) as z:
        return [(i.filename, i.header_offset, i.compress_size, i.file_size, i.compress_type)
                for i in z.infolist() if not i.filename.endswith("/")]


class GameFiles:
    """Index de tous les fichiers du jeu : `read('vehicles/...')`."""

    def __init__(self, root: str | Path, cache_dir: str | Path, progress=None):
        self.root = Path(root)
        self.packages = self.root / "res" / "packages"
        if not self.packages.is_dir():
            raise GameError(f"« {root} » n'est pas un dossier World of Tanks : res/packages est introuvable.")
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.version, self.res_mods = self._active_res_mods()
        self._local = threading.local()
        self.pkgs: list[str] = []
        self.index: dict[str, tuple[int, int, int, int, int]] = {}
        self.names: dict[str, str] = {}
        self._load_index(progress or (lambda *_: None))

    # -- version ------------------------------------------------------------
    def _active_res_mods(self) -> tuple[str, Path]:
        """paths.xml désigne le dossier res_mods réellement lu par le client."""
        try:
            raw = (self.root / "paths.xml").read_text("utf-8", "replace")
            m = re.search(r"res_mods[/\\]([^<\s/\\]+)", raw)
            if m:
                return m[1], self.root / "res_mods" / m[1]
        except OSError:
            pass
        dirs = [d for d in (self.root / "res_mods").glob("*") if d.is_dir() and re.match(r"^\d+(\.\d+)+$", d.name)]
        if not dirs:
            raise GameError("Impossible de déterminer la version du jeu (paths.xml et res_mods illisibles).")
        best = max(dirs, key=lambda d: [int(x) for x in d.name.split(".")])
        return best.name, best

    @property
    def realm(self) -> str:
        try:
            raw = (self.root / "version.xml").read_text("utf-8", "replace")
        except OSError:
            return "?"
        m = re.search(r"<realm>\s*(\w+)", raw)
        if m:
            return m[1].upper()
        return "RU" if re.search(r"Tanki|Lesta|Мир танков", raw) else "?"

    # -- index --------------------------------------------------------------
    def _load_index(self, progress) -> None:
        files = sorted(self.packages.glob("*.pkg"))
        # Les cartes, sons et interfaces ne contiennent pas de chars : les ignorer rend l'ouverture bien plus rapide.
        skip = re.compile(r"^(\d+_|audioww|gui-|h\d+_|hangar_)", re.I)
        files = [f for f in files if not skip.match(f.name)]
        if not files:
            raise GameError("Aucun paquet .pkg trouvé dans res/packages.")
        sig = hashlib.sha1(repr([CACHE_VERSION] + [(f.name, f.stat().st_size, f.stat().st_mtime_ns) for f in files]).encode()).hexdigest()
        cache = self.cache_dir / f"index_{hashlib.sha1(str(self.root).lower().encode()).hexdigest()[:12]}.bin"
        if cache.is_file():
            try:
                data = pickle.loads(zlib.decompress(cache.read_bytes()))
                if data["sig"] == sig:
                    self.pkgs, self.index, self.names = data["pkgs"], data["index"], data["names"]
                    return
            except Exception:  # cache illisible : on le reconstruit
                pass
        self.pkgs = [str(f) for f in files]
        done = 0
        with ThreadPoolExecutor(4) as pool:
            for n, entries in enumerate(pool.map(_index_pkg, self.pkgs)):
                for name, off, csize, size, method in entries:
                    key = name.lower()
                    self.index[key] = (n, off, csize, size, method)
                    self.names[key] = name
                done += 1
                progress(done / len(files), f"Lecture de {os.path.basename(self.pkgs[n])}")
        tmp = cache.with_suffix(".tmp")
        tmp.write_bytes(zlib.compress(pickle.dumps({"sig": sig, "pkgs": self.pkgs, "index": self.index, "names": self.names}), 1))
        tmp.replace(cache)

    # -- lecture ------------------------------------------------------------
    @staticmethod
    def norm(path: str) -> str:
        return path.strip().replace("\\", "/").lstrip("/").lower()

    def exists(self, path: str) -> bool:
        return self.norm(path) in self.index

    def real_name(self, path: str) -> str:
        """Chemin avec la casse d'origine."""
        return self.names.get(self.norm(path), path.strip().replace("\\", "/"))

    def read(self, path: str) -> bytes:
        entry = self.index.get(self.norm(path))
        if entry is None:
            raise GameError(f"Fichier absent des paquets du jeu : {path}")
        n, off, csize, _size, method = entry
        handles = self._local.__dict__.setdefault("handles", {})
        f = handles.get(n)
        if f is None:
            f = handles[n] = open(self.pkgs[n], "rb")
        f.seek(off)
        head = f.read(30)
        if head[:4] != b"PK\x03\x04":
            raise GameError(f"Paquet modifié pendant la lecture, relance l'application : {self.pkgs[n]}")
        nlen, xlen = struct.unpack_from("<HH", head, 26)
        f.seek(off + 30 + nlen + xlen)
        raw = f.read(csize)
        return raw if method == 0 else zlib.decompress(raw, -15)

    def read_xml(self, path: str):
        return bxml.parse(self.read(path))

    def mod_path(self, path: str) -> Path:
        """Emplacement correspondant dans res_mods, sans pouvoir en sortir."""
        target = (self.res_mods / path.replace("\\", "/").lstrip("/")).resolve()
        if not target.is_relative_to(self.res_mods.resolve()):
            raise GameError(f"Chemin refusé (hors de res_mods) : {path}")
        return target

    def list(self, prefix: str, suffix: str = "") -> list[str]:
        p, s = self.norm(prefix), suffix.lower()
        return [self.names[k] for k in self.index if k.startswith(p) and k.endswith(s)]
