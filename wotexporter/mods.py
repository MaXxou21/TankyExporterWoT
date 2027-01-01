"""Lecture des chars déjà modifiés : dossiers res_mods, autres dossiers, archives .wotmod ou .zip."""
from __future__ import annotations

import copy
import os
import re
import threading
import zipfile
from pathlib import Path

from . import bxml, model
from .bxml import text
from .catalog import STATES, Catalog
from .gamefiles import GameError, GameFiles

INSIDE = re.compile(r"(?:^|/)((?:vehicles|scripts)/.+)$", re.I)
MODEL_EXT = (".model", ".visual_processed", ".visual", ".primitives_processed", ".primitives")
MAX_FILES = 100_000


class ModFiles:
    """Fichiers du jeu recouverts par ceux d'un mod. S'utilise partout à la place de GameFiles."""

    def __init__(self, base: GameFiles, path: str | Path):
        self.base, self.path = base, Path(path)
        self.entries: dict[str, str] = {}  # chemin normalisé -> emplacement réel
        self.names: dict[str, str] = {}
        self._zip, self._lock = None, threading.Lock()
        self._changed: dict[str, bool] = {}
        if self.path.is_dir():
            n = 0
            for folder, _dirs, files in os.walk(self.path):
                rel = os.path.relpath(folder, self.path).replace("\\", "/")
                for f in files:
                    n += 1
                    if n > MAX_FILES:
                        raise GameError(f"« {self.path} » contient trop de fichiers. Choisis le dossier du mod lui-même.")
                    self._add(f if rel == "." else f"{rel}/{f}", os.path.join(folder, f))
        elif self.path.is_file():
            try:
                self._zip = zipfile.ZipFile(self.path)
            except (zipfile.BadZipFile, OSError):
                raise GameError(f"Archive illisible : {self.path}") from None
            for name in self._zip.namelist():
                if not name.endswith("/"):
                    self._add(name, name)
        else:
            raise GameError(f"Mod introuvable : {self.path}")

    def _add(self, name: str, where: str) -> None:
        m = INSIDE.search(name.replace("\\", "/"))
        if m:
            self.entries.setdefault(m[1].lower(), where)
            self.names.setdefault(m[1].lower(), m[1])

    def __getattr__(self, name):  # version, realm, res_mods, mod_path…
        if name == "base":
            raise AttributeError(name)
        return getattr(self.base, name)

    norm = staticmethod(GameFiles.norm)

    def has(self, path: str) -> bool:
        return self.norm(path) in self.entries

    def changed(self, path: str) -> bool:
        """Vrai si le fichier diffère de celui du jeu : beaucoup de mods embarquent de simples copies."""
        key = self.norm(path)
        if key not in self.entries:
            return False
        if key not in self._changed:
            self._changed[key] = not self.base.exists(key) or self.read(key) != self.base.read(key)
        return self._changed[key]

    def exists(self, path: str) -> bool:
        key = self.norm(path)
        if key in self.entries:
            return True
        # Une texture remplacée sans sa version HD ne doit pas être masquée par la HD d'origine.
        if key.endswith("_hd.dds") and key[:-7] + ".dds" in self.entries:
            return False
        return self.base.exists(key)

    def real_name(self, path: str) -> str:
        return self.names.get(self.norm(path)) or self.base.real_name(path)

    def read(self, path: str) -> bytes:
        where = self.entries.get(self.norm(path))
        if where is None:
            return self.base.read(path)
        if self._zip is None:
            return Path(where).read_bytes()
        with self._lock:
            return self._zip.read(where)

    def read_xml(self, path: str):
        return bxml.parse(self.read(path))

    def close(self) -> None:
        if self._zip is not None:
            self._zip.close()


def catalog_for(catalog: Catalog, mod: ModFiles) -> Catalog:
    """Même catalogue, mais les définitions de chars modifiées par le mod sont prises en compte."""
    c = copy.copy(catalog)
    c.g = mod
    return c


def model_files(mod: ModFiles, model_path: str) -> set[str]:
    """Fichiers du mod dont dépend un modèle : géométrie, XML, textures (normales et HD)."""
    found = {model_path}
    try:
        mx = mod.read_xml(model_path)
        base = text(mx, "nodefullVisual") or text(mx, "nodelessVisual") or re.sub(r"\.model$", "", model_path)
        vis = next((base + e for e in (".visual_processed", ".visual") if mod.exists(base + e)), None)
        found |= {base + e for e in MODEL_EXT}
        if vis:
            visual = mod.read_xml(vis)
            geo = text(visual, "primitivesName") or base
            found |= {geo + e for e in MODEL_EXT[3:]}
            for el in visual.iter("material"):
                for path in model.textures(model.material_from_xml(el)).values():
                    found |= {path, path[:-4] + "_hd.dds"}
    except (GameError, ValueError, OSError):
        pass  # modèle illisible : il sera signalé à l'ouverture
    return {mod.norm(p) for p in found if mod.has(p)}


def effects(catalog: Catalog, mod_catalog: Catalog, sel: dict) -> dict:
    """Effets changés par le XML du mod, à reprendre lors du retour vers le jeu."""
    def read(c):
        d = c.detail(sel["tank_id"])
        tu = next((t for t in d["turrets"] if t["tag"] == sel.get("turret")), d["turrets"][-1])
        gun = next((g for g in tu["guns"] if g["tag"] == sel.get("gun")), tu["guns"][-1] if tu["guns"] else {})
        return gun.get("effects", ""), d["hull"]["exhaust"], d["hull"]["exhaustNodes"]
    path = catalog.xml_path(sel["tank_id"])
    if not mod_catalog.g.has(path):
        return {}
    old, new = read(catalog), read(mod_catalog)
    out = {"gunEffect": new[0] if new[0] != old[0] else "", "exhaust": new[1] if new[1] != old[1] else "",
           "exhaustNodes": [n for n in new[2] if n not in old[2]]}
    return {k: v for k, v in out.items() if v}


def scan(catalog: Catalog, mod: ModFiles) -> tuple[list[dict], list[str]]:
    """Chars modifiés d'un mod : (char, style, état), et dossiers non reconnus."""
    by_tag = {t["tag"].lower(): i for i, t in catalog.tanks.items()}
    folders: dict[str, str] = {}
    for key, name in mod.names.items():
        bits = name.split("/")
        if key.startswith("vehicles/") and len(bits) > 3:
            folders.setdefault(bits[2].lower(), bits[2])
    cat = catalog_for(catalog, mod)
    out, unknown = [], []
    for low, name in sorted(folders.items()):
        if low not in by_tag:
            if any(k.split("/")[2] == low and k.endswith(MODEL_EXT) for k in mod.entries if k.startswith("vehicles/")):
                unknown.append(name)
            continue
        out += _scan_tank(cat, mod, by_tag[low])
    return out, unknown


def _scan_tank(cat: Catalog, mod: ModFiles, tank_id: str) -> list[dict]:
    try:
        d = cat.detail(tank_id)
    except (GameError, ValueError):
        return []
    memo: dict[str, int] = {}
    own = f"/{tank_id.split(':', 1)[1].lower()}/"

    def touched(path: str) -> int:
        """2 : modèle modifié, 1 : textures propres au char modifiées, 0 : rien (les textures partagées ne comptent pas)."""
        if path not in memo:
            files = [f for f in model_files(mod, path) if mod.changed(f)] if path and mod.exists(path) else []
            memo[path] = 2 if any(f.endswith(MODEL_EXT) for f in files) else int(any(own in f for f in files))
        return memo[path]
    out = []
    for skin in ["default", *d["skins"]]:
        for state in STATES:
            def hit(comp):
                return touched(comp["models"].get(skin, {}).get(state, ""))  # noqa: B023

            def last(items):  # la dernière pièce modifiée, sinon la dernière tout court
                return next((i for i in reversed(items) if hit(i)), items[-1] if items else None)  # noqa: B023
            if not d["turrets"] or not d["chassis"]:
                continue
            ch = last(d["chassis"])
            tu = next((t for t in reversed(d["turrets"]) if hit(t)), None) or next(
                (t for t in reversed(d["turrets"]) if any(hit(g) for g in t["guns"])), d["turrets"][-1])
            gu = last(tu["guns"])
            parts = [n for n, c in (("Chassis", ch), ("Hull", d["hull"]), ("Turret", tu), ("Gun", gu)) if c and hit(c)]
            if not parts:
                continue
            seg = {**ch["segments"].get("default", {}), **ch["segments"].get(skin, {})} if state == "undamaged" else {}
            out.append({"tank": cat.tanks[tank_id], "skin": skin, "state": state, "chassis": ch["tag"], "turret": tu["tag"],
                        "gun": gu["tag"] if gu else "", "parts": parts,
                        "kind": "model" if any(hit(c) == 2 for c in (ch, d["hull"], tu, gu) if c) else "textures",
                        "segments": any(touched(p) for p in seg.values())})
    return out


def find_sources(game: GameFiles, extra: list[str], where: str = "res_mods") -> list[dict]:
    """Emplacements à examiner : versions de res_mods (travail en cours), .wotmod du jeu (« mods »), ou ajouts à la main (« added »)."""
    if where == "added":
        return [{"path": p, "name": p, "added": True} for p in extra if Path(p).exists()]
    if where == "mods":
        root = game.root / "mods"
        return [{"path": str(f), "name": f"mods\\{f.relative_to(root)}", "added": False} for f in sorted(root.rglob("*.wotmod"))]
    out = []
    res = game.root / "res_mods"
    for d in sorted((p for p in res.glob("*") if p.is_dir()), key=lambda p: [int(x) for x in re.findall(r"\d+", p.name)], reverse=True) if res.is_dir() else ():
        out.append({"path": str(d), "name": f"res_mods\\{d.name}", "added": False})
    return out
