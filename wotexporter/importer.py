"""Blender -> WoT : géométrie, .visual_processed, .model, textures DDS et XML du véhicule."""
from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from xml.etree import ElementTree as ET

import numpy as np
from PIL import Image

from . import blender, bxml, model, primitives as prim, textures
from .bxml import text
from .catalog import Catalog
from .exporter import SWAP, MaterialDB, bone_head, load_project, locators, safe_name, sha1, to_blender
from .gamefiles import GameError, GameFiles
from .mods import ModFiles

from_blender = to_blender  # l'échange Y/Z est sa propre réciproque


class Report:
    def __init__(self):
        self.warnings: list[str] = []
        self.fixes: list[str] = []

    def warn(self, msg: str) -> None:
        if msg not in self.warnings:
            self.warnings.append(msg)

    def fix(self, msg: str) -> None:
        if msg not in self.fixes:
            self.fixes.append(msg)


# ------------------------------------------------------------------ géométrie
def nearest(src: np.ndarray, query: np.ndarray) -> np.ndarray:
    """Indice du sommet de `src` le plus proche de chaque point."""
    out = np.empty(len(query), np.int64)
    s2 = (src ** 2).sum(1)
    step = max(1, 20_000_000 // max(1, len(src)))
    for i in range(0, len(query), step):
        q = query[i:i + step]
        out[i:i + step] = np.argmin(s2 - 2 * (q @ src.T), 1)
    return out


def tangents(pos, nrm, uv, tris):
    """Tangente ~ dP/du et binormale ~ -dP/dv, convention relevée dans les fichiers du jeu."""
    p, u = pos[tris], uv[tris]
    e1, e2 = p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]
    d1, d2 = u[:, 1] - u[:, 0], u[:, 2] - u[:, 0]
    sgn = np.sign(d1[:, 0] * d2[:, 1] - d2[:, 0] * d1[:, 1])[:, None]
    t = (e1 * d2[:, 1:] - e2 * d1[:, 1:]) * sgn
    b = -(e2 * d1[:, :1] - e1 * d2[:, :1]) * sgn

    def unit(v):
        n = np.linalg.norm(v, axis=-1, keepdims=True)
        return v / np.where(n < 1e-12, 1, n)
    t, b = unit(t), unit(b)
    ta, ba = np.zeros_like(pos), np.zeros_like(pos)
    for c in range(3):
        a, d = unit(p[:, (c + 1) % 3] - p[:, c]), unit(p[:, (c + 2) % 3] - p[:, c])
        w = np.arccos(np.clip((a * d).sum(1), -1, 1))[:, None]
        np.add.at(ta, tris[:, c], t * w)
        np.add.at(ba, tris[:, c], b * w)
    ta = ta - nrm * (ta * nrm).sum(1, keepdims=True)
    bad = np.linalg.norm(ta, axis=1) < 1e-6
    if bad.any():
        axis = np.where(np.abs(nrm[bad, :1]) < 0.9, [[1.0, 0, 0]], [[0, 1.0, 0]])
        ta[bad] = np.cross(nrm[bad], axis)
    ta = unit(ta)
    bn = np.cross(nrm, ta)
    bn *= np.where((bn * ba).sum(1, keepdims=True) < 0, -1, 1)
    return ta, bn


def uv_hand(uv_corner: np.ndarray) -> np.ndarray:
    d1, d2 = uv_corner[:, 1] - uv_corner[:, 0], uv_corner[:, 2] - uv_corner[:, 0]
    return np.where(d1[:, 0] * d2[:, 1] - d2[:, 0] * d1[:, 1] < 0, -1, 1)


def quantize(idx: np.ndarray, w: np.ndarray) -> np.ndarray:
    """(n,3) indices + poids -> 8 octets du moteur (os principal en 3e position)."""
    order = np.argsort(-w, axis=1, kind="stable")
    idx, w = np.take_along_axis(idx, order, 1), np.take_along_axis(w, order, 1)
    w = w / np.maximum(w.sum(1, keepdims=True), 1e-9)
    w1 = np.rint(w[:, 1] * 255).astype(np.int32)
    w2 = np.rint(w[:, 2] * 255).astype(np.int32)
    idx = np.where(w > 0, idx, idx[:, :1])
    out = np.zeros((len(idx), 8), np.uint8)
    out[:, 0], out[:, 1], out[:, 2] = idx[:, 2] * 3, idx[:, 1] * 3, idx[:, 0] * 3
    out[:, 5], out[:, 6] = w1, 255 - w1 - w2
    return out


def build_geometry(arr, md: dict, bones: list[str], skin_w, uv2: bool, colour: bool, blend: np.ndarray | None) -> tuple[prim.Geometry, np.ndarray, list[int]]:
    """Construit une Geometry. Retourne aussi les positions dans le repère de la pièce et les matériaux utilisés."""
    k = md["key"]
    loopv = arr[k + "_loopv"]
    pos = from_blender(arr[k + "_pos"].astype(np.float64))
    nrm = from_blender(arr[k + "_nrm"].astype(np.float64))
    uv = arr[k + "_uv"].astype(np.float64) * [1, -1] + [0, 1]
    tmat = arr[k + "_mat"]
    # triangles dégénérés
    p = pos[loopv]
    area = np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
    good = area > 1e-12
    loopv, nrm, uv, tmat = loopv[good], nrm[good], uv[good], tmat[good]
    order = [0, 1, 2] if md["flip"] else [2, 1, 0]
    loopv, nrm, uv = loopv[:, order], nrm[:, order], uv[:, order]
    second = (arr[k + "_uv2"].astype(np.float64) * [1, -1] + [0, 1])[good][:, order] if uv2 and k + "_uv2" in arr else (uv if uv2 else None)
    cols = np.rint(arr[k + "_col"][good][:, order] * 255).astype(np.uint8) if colour and k + "_col" in arr else None
    model_pos = pos
    if blend is not None:  # repère miroir des os
        inv = np.linalg.inv(blend)
        pos = (np.c_[pos, np.ones(len(pos))] @ inv)[:, :3]
        nrm = nrm @ inv[:3, :3]
    hand = uv_hand(uv)

    dt = prim.FORMATS[prim.SKINNED[1] if blend is not None else prim.RIGID[1]]
    chunks, idx_out, groups, uv2_out, col_out, used = [], [], [], [], [], []
    start_v = start_i = 0
    for m in np.unique(tmat):
        sel = tmat == m
        lv = loopv[sel].reshape(-1)
        n_, uv_ = nrm[sel].reshape(-1, 3), uv[sel].reshape(-1, 2)
        pn = prim.pack_normal(n_)
        key = [lv[:, None], pn[:, :3].astype(np.int64), np.rint(uv_ * 1e5).astype(np.int64), np.repeat(hand[sel], 3)[:, None]]
        u2 = second[sel].reshape(-1, 2) if second is not None else None
        c_ = cols[sel].reshape(-1, 4) if cols is not None else None
        if u2 is not None:
            key.append(np.rint(u2 * 1e5).astype(np.int64))
        if c_ is not None:
            key.append(c_.astype(np.int64))
        _, first, inv = np.unique(np.concatenate(key, 1), axis=0, return_index=True, return_inverse=True)
        rank = np.argsort(np.argsort(first))  # ordre de première apparition : bon pour le cache du GPU
        first = np.sort(first)
        tri = rank[inv.reshape(-1)].reshape(-1, 3)
        vp, vn, vu = pos[lv[first]], n_[first], uv_[first]
        vn = vn / np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-9)
        t, b = tangents(vp, vn, vu, tri)
        v = np.zeros(len(first), dt)
        v["pos"], v["uv"], v["normal"] = vp, vu, pn[first]
        v["tangent"], v["binormal"] = prim.pack_normal(t), prim.pack_normal(b)
        if blend is not None:
            v["bones"] = skin_w[lv[first]]
        chunks.append(v)
        idx_out.append(tri + start_v)
        if u2 is not None:
            uv2_out.append(u2[first])
        if c_ is not None:
            col_out.append(c_[first])
        groups.append(prim.Group(start_i, len(tri), start_v, len(first)))
        used.append(int(m))
        start_v += len(first)
        start_i += len(tri) * 3
    if not chunks:
        raise GameError(f"« {md['name']} » ne contient aucune face valide.")
    geo = prim.Geometry(np.concatenate(chunks), np.concatenate(idx_out).astype(np.uint32), groups,
                        np.concatenate(uv2_out) if uv2_out else None, np.concatenate(col_out) if col_out else None)
    return geo, model_pos[np.unique(loopv)], used


def regroup(meshes: list[dict], arr: dict) -> list[dict]:
    """Recolle les pièces séparées à l'export : dans le jeu, chaque objet en plus coûte un affichage."""
    fields = ("uv2", "col", "bi")
    groups: dict[tuple, list[dict]] = {}
    for md in meshes:
        key = (md["origin"], md["skinned"], md["flip"], *(f"{md['key']}_{f}" in arr for f in fields)) if md.get("origin") else (md["key"],)
        groups.setdefault(key, []).append(md)
    out = []
    for key, items in groups.items():
        if len(items) == 1:
            out.append(items[0])
            continue
        names = list(dict.fromkeys(n for md in items for n in (md["materials"] or [None])))
        bones = list(dict.fromkeys(b for md in items for b in md["groups"]))
        new, at, stack = f"{items[0]['key']}r", 0, {}
        for md in items:
            k = md["key"]
            own = md["materials"] or [None]
            lut = np.array([names.index(n) for n in own])
            stack.setdefault("loopv", []).append(arr[k + "_loopv"] + at)
            stack.setdefault("mat", []).append(lut[np.clip(arr[k + "_mat"], 0, len(own) - 1)])
            at += len(arr[k + "_pos"])
            if k + "_bi" in arr:  # le FBX perd les groupes vides : chaque pièce a sa propre numérotation
                arr[k + "_bi"] = np.array([*(bones.index(b) for b in md["groups"]), -1])[arr[k + "_bi"]]
            for f in ("pos", "nrm", "uv", "uv2", "col", "bi", "bw"):
                if f"{k}_{f}" in arr:
                    stack.setdefault(f, []).append(arr[f"{k}_{f}"])
        for f, v in stack.items():
            arr[f"{new}_{f}"] = np.concatenate(v)
        out.append({**items[0], "key": new, "name": key[0], "materials": names, "groups": bones})
    return out


# ------------------------------------------------------------------ matériaux
class Materials:
    """Retrouve ou fabrique le matériau WoT correspondant à chaque matériau Blender."""

    def __init__(self, game: GameFiles, project: dict, folder: Path, db: MaterialDB, extracted: dict, tex_prefix: str, report: Report):
        self.g, self.project, self.folder, self.db = game, project, folder, db
        self.src, self.prefix, self.report = extracted, tex_prefix, report
        self.files: dict[str, bytes] = {}
        self.by_stem = {os.path.splitext(k)[0].lower(): k for k in project["textures"]}
        self._cache: dict[str, str] = {}
        self._changed: dict[str, bool] = {}
        self._homes: dict[Path, tuple | None] = {}

    def _emit(self, im: Image.Image, stem: str, fmt: str | None, key: str) -> str:
        """Encode une image en DDS, une seule fois, et renvoie son chemin dans le jeu."""
        if key not in self._cache:
            path, n = f"{self.prefix}/{safe_name(stem)}.dds", 2
            while path.lower() in {f.lower() for f in self.files} or self.g.exists(path):
                path, n = f"{self.prefix}/{safe_name(stem)}_{n}.dds", n + 1
            self.files[path] = textures.encode_dds(im, fmt)
            self._cache[key] = path
        return self._cache[key]

    def _open(self, info: dict) -> Image.Image | None:
        path = info.get("saved") or info.get("path")
        try:
            im = Image.open(path)
            im.load()
            return im
        except (OSError, ValueError, TypeError, AttributeError):
            self.report.warn(f"Image illisible : {info.get('name')} ({path or 'non enregistrée'})")
            return None

    def _project_png(self, info: dict) -> str | None:
        """Nom du PNG du projet auquel correspond cette image Blender."""
        name = os.path.basename(info.get("path") or "").lower()
        stem = os.path.splitext(name)[0]
        return self.by_stem.get(stem) or self.by_stem.get(info["name"].lower())

    def _file_changed(self, png: str) -> bool:
        if png not in self._changed:
            f = self.folder / "textures" / png
            self._changed[png] = f.is_file() and sha1(f.read_bytes()) != self.project["textures"][png]["sha1"]
        return self._changed[png]

    def _same_pixels(self, info: dict, png: str) -> bool:
        """Une image intégrée au fichier (packée, GLB) est-elle identique à celle exportée ?"""
        im = self._open(info)
        if im is None:
            return True
        with Image.open(self.folder / "textures" / png) as ref:
            if ref.size != im.size:
                return False
            mode = "RGBA" if "A" in im.mode and "A" in ref.mode else "RGB"
            diff = np.abs(np.asarray(im.convert(mode), np.int16) - np.asarray(ref.convert(mode), np.int16))
        return int(diff.max()) <= 3

    def _slot(self, slot: str, game_path: str, info: dict | None) -> str:
        """Chemin final d'une texture : celle du jeu si intacte, sinon une nouvelle DDS."""
        role = textures.ROLES[slot]
        fmt = "DXT1" if role == "GMM" else "DXT5" if role in ("ANM", "AO") else None
        original = next((k for k, v in self.project["textures"].items() if v["game"].lower() == game_path.lower()), None)
        if info:
            png = self._project_png(info)
            embedded = png is not None and info.get("saved") and (self.folder / "textures" / png).is_file() and not self._same_pixels(info, png)
            if info["dirty"] or embedded:
                im = self._open(info)
                if im is not None:
                    return self._emit(im, (png or info["name"]).rsplit(".", 1)[0], fmt, "dirty:" + info["name"])
            elif png is None and os.path.basename(game_path).rsplit(".", 1)[0].lower() != info["name"].lower():
                im = self._open(info)
                if im is not None:
                    return self._emit(im, info["name"], fmt, "img:" + (info.get("path") or info["name"]))
            elif png is not None and not self._file_changed(png):
                return self.project["textures"][png]["game"]
            elif png is not None:
                original = png
        if original and self._file_changed(original):
            with Image.open(self.folder / "textures" / original) as im:
                return self._emit(im, original.rsplit(".", 1)[0], fmt, "file:" + original)
        return game_path

    def _home(self, src: dict | None) -> tuple | None:
        """(dossier, projet, fichiers du mod) d'une pièce reprise d'un AUTRE projet, d'après l'emplacement de ses images."""
        infos = [*(src or {}).get("slots", {}).values(), *(v["image"] for v in (src or {}).get("pbr", {}).values())]
        for info in infos:
            if not info or not info.get("path"):
                continue
            folder = Path(info["path"]).parent.parent
            if folder not in self._homes:
                self._homes[folder] = None
                if folder.resolve() != self.folder.resolve() and (folder / "project.json").is_file():
                    try:
                        other = load_project(folder)
                        if other.get("id") != self.project.get("id"):  # sinon : simple copie de ce projet
                            base = getattr(self.g, "base", self.g)
                            self._homes[folder] = (folder, other, ModFiles(base, folder / "source") if (folder / "source").is_dir() else None)
                    except GameError:
                        pass
            if self._homes[folder]:
                return self._homes[folder]
        return None

    def _foreign_slot(self, home: tuple, slot: str, game_path: str, info: dict | None) -> str:
        """Texture d'une pièce venue d'un autre projet : celle du jeu si elle y existe, sinon copiée dans ce mod."""
        folder, other, mod = home
        role = textures.ROLES[slot]
        fmt = "DXT1" if role == "GMM" else "DXT5" if role in ("ANM", "AO") else None
        png = next((k for k, v in other["textures"].items() if v["game"].lower() == game_path.lower()), None)
        stem = os.path.basename(game_path).rsplit(".", 1)[0]
        file = folder / "textures" / png if png else None
        swapped = info and (info["dirty"] or (info.get("path") and (png is None or os.path.basename(info["path"]).lower() != png.lower())))
        if swapped:
            im = self._open(info)
            if im is not None:
                return self._emit(im, info["name"], fmt, f"{'dirty' if info['dirty'] else 'img'}:{info.get('path') or info['name']}")
        if file and file.is_file() and sha1(file.read_bytes()) != other["textures"][png]["sha1"]:
            with Image.open(file) as im:
                return self._emit(im, stem, fmt, f"file:{file}")
        base = getattr(self.g, "base", self.g)
        hd = game_path[:-4] + "_hd.dds"
        if mod and mod.has(game_path) and (mod.changed(game_path) or mod.changed(hd)):
            key = f"copy:{folder}:{game_path.lower()}"
            if key not in self._cache:
                taken = {f.lower() for f in self.files}
                path, n = f"{self.prefix}/{safe_name(stem)}.dds", 2
                while path.lower() in taken or self.g.exists(path):
                    path, n = f"{self.prefix}/{safe_name(stem)}_{n}.dds", n + 1
                self.files[path] = mod.read(game_path)
                if mod.has(hd):
                    self.files[path[:-4] + "_hd.dds"] = mod.read(hd)
                self._cache[key] = path
            return self._cache[key]
        if not base.exists(game_path) and file and file.is_file():
            with Image.open(file) as im:
                return self._emit(im, stem, fmt, f"file:{file}")
        return game_path

    def convert(self, name: str | None, skinned: bool, template: dict | None, has_uv2: bool) -> dict:
        src = self.src.get(name) if name else None
        base = src["base"] if src else ""
        known = None
        if src and "wot_props" in src:
            try:
                known = {"identifier": src.get("wot_identifier", base), "fx": src.get("wot_fx", ""), "props": json.loads(src["wot_props"])}
            except ValueError:
                self.report.warn(f"Réglages WoT illisibles sur le matériau « {name} » : valeurs d'origine reprises.")
        if known is None:
            known = self.project["materials"].get(base) or self.db.data.get(base)
        if known is None:
            mat = self._custom(name, src, template)
        else:
            mat = {"identifier": known["identifier"], "fx": known["fx"], "extra": known.get("extra") or [["collisionFlags", "0"], ["materialKind", "0"]],
                   "props": [list(p) for p in known["props"]]}
            home = self._home(src)
            for p in mat["props"]:
                if p[1] == "Texture" and p[0] in textures.ROLES and p[2]:
                    info = (src or {}).get("slots", {}).get(p[0]) or self._simple_info(src, p[0])
                    p[2] = self._foreign_slot(home, p[0], p[2], info) if home else self._slot(p[0], p[2], info)
        self._check_textures(mat)
        return self._fit_shader(mat, skinned, has_uv2, name)

    @staticmethod
    def _simple_info(src: dict | None, slot: str) -> dict | None:
        """FBX/GLB : les nœuds n'ont plus de nom, seule la couleur de base est identifiable."""
        if src and slot == "diffuseMap" and "base" in src.get("pbr", {}):
            return src["pbr"]["base"]["image"]
        return None

    def _check_textures(self, mat: dict) -> None:
        for p in mat["props"]:
            if p[1] == "Texture" and p[2] and isinstance(self.g, ModFiles):  # textures propres au mod de départ
                for path in (p[2], p[2][:-4] + "_hd.dds"):
                    if path not in self.files and self.g.has(path):
                        self.files[self.g.real_name(path)] = self.g.read(path)
            if p[1] == "Texture" and p[2] and p[2] not in self.files and not self.g.exists(p[2]) and not self.g.mod_path(p[2]).is_file():
                self.report.warn(f"Texture introuvable dans le jeu : {p[2]} (matériau {mat['identifier']})")

    def _custom(self, name: str | None, src: dict | None, template: dict | None) -> dict:
        """Matériau créé par l'utilisateur : converti en matériau de char PBS complet."""
        label = safe_name(name or "sans_materiau")
        pbr = (src or {}).get("pbr", {})

        def img(key):
            return self._open(pbr[key]["image"]) if key in pbr and pbr[key]["image"] else None
        chan = {"Red": 0, "Green": 1, "Blue": 2, "Alpha": 3, "Color": 1}
        base, normal, rough, metal, alpha = (img(k) for k in ("base", "normal", "rough", "metal", "alpha"))
        am = self._emit(textures.make_am(base, (src or {}).get("colour")), label + "_AM", "DXT1", f"am:{name}")
        anm = self._emit(textures.make_anm(normal, alpha), label + "_ANM", "DXT5", f"anm:{name}")
        gmm = self._emit(textures.make_gmm(rough, metal, (src or {}).get("roughness", 0.6), (src or {}).get("metallic", 0.0),
                                           chan.get(pbr.get("rough", {}).get("channel"), 1), chan.get(pbr.get("metal", {}).get("channel"), 2)),
                         label + "_GMM", "DXT1", f"gmm:{name}")
        ao = self._emit(textures.make_ao(), "neutre_AO", "DXT5", "ao")
        new = {"diffuseMap": am, "normalMap": anm, "metallicGlossMap": gmm, "excludeMaskAndAOMap": ao}
        props = [list(p) for p in template["props"]] if template else [
            ["g_useNormalPackDXT1", "Bool", "false"], ["g_useDetailMetallic", "Bool", "false"]]
        props = [p for p in props if p[0] not in new and p[0] != "alphaTestEnable"]
        props = [[k, "Texture", v] for k, v in new.items()] + props + [["alphaTestEnable", "Bool", "true" if alpha else "false"]]
        if alpha and not any(p[0] == "alphaReference" for p in props):
            props.append(["alphaReference", "Int", "64"])
        self.report.fix(f"Matériau « {name or 'aucun'} » converti en matériau de char WoT (textures AM, ANM, GMM et AO créées).")
        return {"identifier": f"tank_{label}"[:60], "fx": "shaders/std_effects/PBS_tank.fx", "props": props, "extra": [["collisionFlags", "0"], ["materialKind", "0"]]}

    def _fit_shader(self, mat: dict, skinned: bool, has_uv2: bool, name: str | None) -> dict:
        fx = mat["fx"] or "shaders/std_effects/PBS_tank.fx"
        is_skin = "_skinned" in fx
        if is_skin != skinned or ("uvtransform" in fx and not has_uv2):
            if skinned:
                cand = fx if is_skin else fx.replace(".fx", "_skinned.fx")
                new = cand if "PBS_tank" in cand and "uvtransform" not in cand or "PBS_ext" in cand else "shaders/std_effects/PBS_tank_skinned.fx"
            else:
                cand = fx.replace("_skinned", "")
                new = cand if re.search(r"PBS_(tank|ext)\.fx$", cand) else "shaders/std_effects/PBS_tank.fx"
            if new != fx:
                self.report.fix(f"Shader de « {name} » adapté : {os.path.basename(fx)} -> {os.path.basename(new)}.")
                mat["identifier"] = re.sub(r"_skinned$", "", mat["identifier"]) + ("_skinned" if skinned else "")
            fx = new
        mat["fx"] = fx
        return mat


# ------------------------------------------------------------------ pièce
def _fmt(v) -> str:
    return " ".join(f"{x + 0.0:.6f}" for x in v)


def update_nodes(visual: ET.Element, m: model.Model, ext: dict, report: Report, part: str) -> None:
    """Répercute les points d'ancrage HP_ et les pivots déplacés ou ajoutés dans Blender."""
    world = {n: node.world.copy() for n, node in m.nodes.items()}
    changed: set[str] = set()
    orig = {loc["name"]: np.array(loc["matrix"]) for loc in locators(m)}
    added: dict[str, np.ndarray] = {}
    seen = set()
    for loc in ext["locators"]:
        name, mat = loc["name"], np.array(loc["matrix"], float)
        if name in seen:
            continue
        seen.add(name)
        bw = (SWAP @ mat @ SWAP).T
        if name in orig:
            # Blender ne conserve pas les matrices miroir : on ne remplace que ce qui a vraiment bougé.
            o = orig[name]
            det = np.linalg.det(o[:3, :3])
            moved = np.abs(o[:3, 3] - mat[:3, 3]).max() > 1e-3
            turned = det > 0 and np.abs(o[:3, :3] / np.cbrt(det) - mat[:3, :3]).max() > 5e-3
            if turned:
                world[name] = bw
            elif moved:
                world[name][3, :3] = bw[3, :3]
            if moved or turned:
                changed.add(name)
        elif name.startswith("HP_"):
            added[name] = bw
        elif not name.startswith(("Track_", "W_", "WD_")):
            report.warn(f"{part} : l'empty « {name} » est ignoré (un point d'ancrage WoT commence par HP_).")
    for b in ext["bones"]:
        name = b["name"]
        node = m.nodes.get(name)
        if node is None or not name.endswith("_BlendBone") or node.parent not in world:
            continue
        head = from_blender(np.array(b["head"], float))
        if np.abs(head - bone_head(m, name)).max() > 2e-3:
            world[node.parent][3, :3] = head
            changed.add(node.parent)
    if changed:
        report.fix(f"{part} : points déplacés mis à jour dans le XML ({', '.join(sorted(changed))}).")

    els: dict[str, ET.Element] = {}

    def rec(el, parent):
        name = text(el, "identifier")
        els.setdefault(name, el)
        if changed and (name in changed or parent in changed):
            local = world[name] @ np.linalg.inv(world[parent] if parent else np.eye(4))
            tr = el.find("transform")
            for i in range(4):
                tr.find(f"row{i}").text = _fmt(local[i, :3])
        for c in el.findall("node"):
            rec(c, name)
    for n in visual.findall("node"):
        rec(n, None)
    if added:
        sibling = next((m.nodes[n].parent for n in orig if "gunFire" not in n and m.nodes[n].parent), None)
        parent = sibling or next(iter(m.nodes))
        for name, bw in added.items():
            local = bw @ np.linalg.inv(world[parent])
            el = ET.SubElement(els[parent], "node")
            ET.SubElement(el, "identifier").text = name
            tr = ET.SubElement(el, "transform")
            for i in range(4):
                ET.SubElement(tr, f"row{i}").text = _fmt(local[i, :3])
        report.fix(f"{part} : points d'ancrage ajoutés au XML ({', '.join(added)}).")


def _skin_weights(arr, md: dict, m: model.Model, report: Report) -> tuple[list[str], np.ndarray]:
    """Noms d'os utilisés + 8 octets par sommet. Les sommets sans poids héritent du sommet d'origine le plus proche."""
    k = md["key"]
    n = len(arr[k + "_pos"])
    known = []
    for mesh in m.meshes:
        known += [b for b in mesh.bones if b not in known]
    bid = {b: i for i, b in enumerate(known)}
    idx, w = np.zeros((n, 3), np.int64), np.zeros((n, 3))
    if k + "_bi" in arr:
        lut = np.full(len(md["groups"]) + 1, -1)
        ignored = []
        for i, g in enumerate(md["groups"]):
            g0 = re.sub(r"\.\d{3,}$", "", g)
            lut[i] = bid.get(g0, bid.get(g0 + "_BlendBone", -1))
            if lut[i] < 0:
                ignored.append(g)
        bi, bw = lut[arr[k + "_bi"]], arr[k + "_bw"].astype(float)
        if ignored and (lut[:-1] < 0).any():
            report.warn(f"« {md['name']} » : groupes de sommets inconnus ignorés ({', '.join(ignored[:5])}{'…' if len(ignored) > 5 else ''}).")
        bw = np.where(bi >= 0, bw, 0)
        o = np.argsort(-bw, 1, kind="stable")[:, :3]
        idx, w = np.take_along_axis(bi, o, 1), np.take_along_axis(bw, o, 1)
        idx = np.maximum(idx, 0)
    free = w.sum(1) < 1e-4
    if free.any():
        sp, si, sw = [], [], []
        for mesh in m.meshes:
            if mesh.bones:
                lut = np.array([bid[b] for b in mesh.bones])
                sp.append(mesh.pos)
                si.append(lut[mesh.bone_idx])
                sw.append(mesh.bone_w)
        near = nearest(np.concatenate(sp).astype(float), from_blender(arr[k + "_pos"][free].astype(float)))
        idx[free], w[free] = np.concatenate(si)[near], np.concatenate(sw)[near]
        report.fix(f"« {md['name']} » : {int(free.sum())} sommets sans poids rattachés automatiquement à l'os le plus proche.")
    used = np.unique(idx[w > 0])
    if len(used) > 85:
        raise GameError(f"« {md['name']} » utilise {len(used)} os : le maximum est de 85. Sépare l'objet en deux.")
    remap = np.zeros(len(known), np.int64)
    remap[used] = np.arange(len(used))
    return [known[i] for i in used], quantize(remap[idx], w)


def build_part(game: GameFiles, part: dict, ext: dict, arr, mats: Materials, target: str, keep_lods: bool, report: Report) -> dict[str, bytes]:
    """Produit .model, .visual_processed et .primitives_processed pour une pièce."""
    m = model.load(game, part["model"])
    label = part["part"]
    any_skin = any(mesh.bones for mesh in m.meshes)
    any_rigid = any(not mesh.bones for mesh in m.meshes)
    template = next((mt for mesh in m.meshes for mt in mesh.materials if "PBS_tank" in mt["fx"] and "uvtransform" not in mt["fx"]), None)
    visual = model.clone(m.visual_xml)
    visual.tag = "root"
    for tag in ("renderSet", "primitivesName", "customBsp", "boundingBox", "geometrySize"):
        for el in visual.findall(tag):
            visual.remove(el)
    update_nodes(visual, m, ext, report, label)
    tail = [el for el in visual if el.tag != "node"]
    for el in tail:
        visual.remove(el)

    writer = prim.Writer()
    names: set[str] = set()
    lo, hi = np.full(3, np.inf), np.full(3, -np.inf)
    root_node = next(iter(m.nodes), "Scene Root")
    for md in ext["meshes"]:
        k = md["key"]
        skinned = any_skin and (md["skinned"] is not False or not any_rigid)
        if md["skinned"] is None and any_skin and any_rigid:
            skinned = bool(md["groups"])
        bones, packed, blend = [], None, None
        if skinned:
            bones, packed = _skin_weights(arr, md, m, report)
            blend = m.nodes[bones[0]].world
            if any(np.abs(m.nodes[b].world - blend).max() > 1e-3 for b in bones):
                raise GameError(f"{label} : squelette non standard, export impossible sans déformation.")
        slots = md["materials"] or [None]
        fx_names = [((mats.src.get(s) or {}).get("wot_fx") or (mats.project["materials"].get((mats.src.get(s) or {}).get("base", "")) or {}).get("fx", "")) if s else "" for s in slots]
        want_uv2 = k + "_uv2" in arr or any("uvtransform" in f or "crash" in f for f in fx_names)
        geo, pts, used = build_geometry(arr, md, bones, packed, want_uv2, True, blend)
        name = base = re.sub(r"\.", "_", safe_name(md["name"]))
        n = 2
        while name.lower() in names:
            name, n = f"{base}_{n}", n + 1
        names.add(name.lower())
        writer.add(name, geo)
        lo, hi = np.minimum(lo, pts.min(0)), np.maximum(hi, pts.max(0))

        rs = ET.SubElement(visual, "renderSet")
        ET.SubElement(rs, "treatAsWorldSpaceObject").text = "true" if skinned else "false"
        for b in bones or [root_node]:
            ET.SubElement(rs, "node").text = b
        ge = ET.SubElement(rs, "geometry")
        ET.SubElement(ge, "vertices").text = f"{name}.vertices"
        if geo.uv2 is not None:
            ET.SubElement(ge, "stream").text = f"{name}.uv2"
        if geo.colour is not None:
            ET.SubElement(ge, "stream").text = f"{name}.colour"
        ET.SubElement(ge, "primitive").text = f"{name}.indices"
        for i, (g, slot) in enumerate(zip(geo.groups, used)):
            pg = ET.SubElement(ge, "primitiveGroup")
            pg.text = str(i)
            mat = mats.convert(slots[slot] if slot < len(slots) else None, skinned, template, geo.uv2 is not None)
            pg.append(model.material_to_xml(mat))
            v = geo.vertices["pos"][g.start_vertex:g.start_vertex + g.vertices]
            ET.SubElement(pg, "groupOrigin").text = _fmt((v.min(0) + v.max(0)) / 2)
    visual.extend(tail)

    def box(parent, tag):
        b = ET.SubElement(parent, tag)
        ET.SubElement(b, "min").text, ET.SubElement(b, "max").text = _fmt(lo), _fmt(hi)
    box(visual, "boundingBox")
    data = writer.tobytes()
    ET.SubElement(visual, "geometrySize").text = str(sum(len(b) for _, b in writer.parts))

    # Les LOD éloignés à conserver sont ceux de la cible, pas ceux du modèle de départ.
    same = target.lower() == part["model"].lower() or not game.exists(target)
    base = getattr(game, "base", game)  # un mod repris n'a pas toujours de LOD : ceux du jeu font foi
    mx = base.read_xml(target) if base.exists(target) and (keep_lods or not same) else model.clone(m.model_xml)
    mx.tag = "root"
    stem = re.sub(r"\.model$", "", target)
    for tag in ("nodefullVisual", "nodelessVisual", "visibilityBox"):
        for el in mx.findall(tag):
            mx.remove(el)
    if not keep_lods:  # sans <parent>, ce modèle est utilisé à toutes les distances
        for tag in ("parent", "extent"):
            for el in mx.findall(tag):
                mx.remove(el)
    nv = ET.Element("nodefullVisual")
    nv.text = stem
    mx.insert(0, nv)
    box(mx, "visibilityBox")
    return {f"{stem}.model": bxml.dumps(mx).encode("utf-8"),
            f"{stem}.visual_processed": bxml.dumps(visual).encode("utf-8"),
            f"{stem}.primitives_processed": data}


# ------------------------------------------------------------------ XML du véhicule
def vehicle_xml(catalog: Catalog, tank_id: str, edits: dict, exhaust_nodes_added: list[str], sel: dict, report: Report) -> dict[str, bytes]:
    """Modifie uniquement les champs visuels (effets) de la définition du char."""
    x = catalog.xml(tank_id)
    changed = []
    gun_fx = (edits.get("gunEffect") or "").strip()
    if gun_fx:
        detail = catalog.detail(tank_id)
        turret = next((t for t in detail["turrets"] if t["tag"] == sel.get("turret")), detail["turrets"][-1])
        gun = next((g for g in turret["guns"] if g["tag"] == sel.get("gun")), turret["guns"][-1] if turret["guns"] else None)
        for group in (c for c in x if re.fullmatch(r"turrets\d+", c.tag)):
            el = group.find(f"{turret['tag']}/guns/{gun['tag']}") if gun else None
            if el is not None and catalog._gun_effect(tank_id, el) != gun_fx:
                fx = el.find("effects")
                if fx is None:
                    fx = ET.SubElement(el, "effects")
                fx.text = gun_fx
                changed.append(f"effet de tir = {gun_fx}")
    ex = x.find("hull/exhaust")
    if ex is not None:
        pixie = (edits.get("exhaust") or "").strip()
        if pixie and pixie != text(ex, "pixie"):
            (ex.find("pixie") if ex.find("pixie") is not None else ET.SubElement(ex, "pixie")).text = pixie
            changed.append(f"fumée d'échappement = {pixie}")
        cur = text(ex, "nodes").split()
        nodes = cur + [n for n in exhaust_nodes_added if n not in cur]
        if nodes != cur:
            (ex.find("nodes") if ex.find("nodes") is not None else ET.SubElement(ex, "nodes")).text = " ".join(nodes)
            changed.append(f"sorties d'échappement = {' '.join(nodes)}")
    if not changed:
        return {}
    for el in [c for c in x if ":" in c.tag]:  # déclaration d'espace de noms, inutile en texte
        x.remove(el)
    report.fix("XML du véhicule généré : " + " ; ".join(changed) + ".")
    return {catalog.xml_path(tank_id): bxml.dumps(x).encode("utf-8")}


# ------------------------------------------------------------------ vérification
def verify(files: dict[str, bytes]) -> None:
    """Relit chaque fichier produit comme le ferait le jeu. Lève une erreur à la moindre incohérence."""
    for path, data in files.items():
        if path.endswith((".xml", ".model")):
            bxml.parse(data)
        if not path.endswith(".visual_processed"):
            continue
        v = bxml.parse(data)
        nodes = model.read_nodes(v)
        p = prim.Primitives(files[path.replace(".visual_processed", ".primitives_processed")])
        for rs in v.findall("renderSet"):
            g = rs.find("geometry")
            geo = p.geometry(text(g, "vertices"), text(g, "primitive"), [text(s) for s in g.findall("stream")])
            skinned = text(rs, "treatAsWorldSpaceObject") == "true"
            bones = [text(n) for n in rs.findall("node")]
            problems = []
            if geo.skinned != skinned:
                problems.append("format de sommets et treatAsWorldSpaceObject incompatibles")
            if any(b not in nodes for b in bones):
                problems.append("os absent de la hiérarchie")
            if skinned and int(geo.vertices["bones"][:, :3].max()) // 3 >= len(bones):
                problems.append("indice d'os hors limites")
            if len(g.findall("primitiveGroup")) != len(geo.groups):
                problems.append("nombre de matériaux incohérent")
            if not np.isfinite(geo.vertices["pos"]).all():
                problems.append("positions invalides")
            for fx in g.iter("fx"):
                if ("_skinned" in (fx.text or "")) != skinned:
                    problems.append(f"shader {fx.text} incompatible")
            if problems:
                raise GameError(f"Contrôle du résultat échoué pour {path} : {', '.join(problems)}")


def convert(game: GameFiles, catalog: Catalog, db: MaterialDB, blender_exe: str | None, source: Path, opts: dict, progress=lambda *_: None) -> dict:
    """Convertit un fichier Blender en fichiers de mod (en mémoire). `opts` : target_skin, parts, keep_lods, gunEffect, exhaust."""
    source = Path(source)
    project = load_project(source.parent)
    report = Report()
    tank_id, sel = project["tank"]["id"], project["selection"]
    if project["game_version"] != game.version:
        report.warn(f"Projet créé avec la version {project['game_version']} du jeu, installation prévue pour {game.version}.")
    target_skin = opts.get("target_skin") or sel.get("skin", "default")
    targets = {p["part"]: p for p in catalog.resolve(**{**sel, "skin": target_skin})}
    if (source.parent / "source").is_dir():
        game = ModFiles(game, source.parent / "source")
    kept = project.get("effects") or {}
    opts = {**opts, **{k: opts.get(k) or kept.get(k) for k in ("gunEffect", "exhaust")}}
    wanted = opts.get("parts") or [p["part"] for p in project["parts"]]
    tag = project["tank"]["tag"]
    files: dict[str, bytes] = {}
    with tempfile.TemporaryDirectory(prefix="wotexp_") as tmp:
        progress(0.1, "Lecture du fichier dans Blender")
        ext = blender.run(blender_exe, {"action": "extract", "input": str(source), "out_dir": tmp})
        for w in ext["warnings"]:
            report.warn(w)
        if not ext["parts"]:
            raise GameError("Aucune pièce WoT dans ce fichier : les empties WOT_Hull, WOT_Turret, WOT_Gun et WOT_Chassis sont introuvables.")
        folder = os.path.dirname(re.sub(r"/(normal|crash)/.*$", "/x", project["parts"][0]["model"]))
        mats = Materials(game, project, source.parent, db, ext["materials"], f"{folder}/wotexporter_{safe_name(project['label'])}", report)
        extra_exhaust: list[str] = list(kept.get("exhaustNodes", []))
        with np.load(os.path.join(tmp, "arrays.npz")) as npz:
            arr = {k: npz[k] for k in npz.files}
        todo = [p for p in project["parts"] if p["part"] in wanted]
        for i, part in enumerate(todo):
            name = part["part"]
            progress(0.3 + 0.5 * i / max(1, len(todo)), f"Reconstruction de {name}")
            e = ext["parts"].get(name)
            if e is None or not e["meshes"]:
                report.warn(f"{name} : aucun maillage dans le fichier, la pièce du jeu reste inchangée.")
                continue
            off = from_blender(np.array(e["offset"], float))
            if not name.startswith("Track") and np.abs(off - part["offset"]).max() > 5e-3:
                report.warn(f"{name} : la racine WOT_{name} a été déplacée. Ce déplacement n'est pas exporté : déplace les maillages, pas la racine.")
            own = {safe_name(z.name).lower() for z in model.load(game, part["model"]).meshes}

            def original(md):  # les projets d'avant la 1.3 n'ont pas de marque de provenance : seul le nom renseigne
                if md.get("from"):
                    return md["from"] == project["id"]
                return re.sub(r"\.\d{3,}$", "", md["name"]).lower() in own or md.get("origin", "").lower() in own
            if not any(map(original, e["meshes"])):
                report.warn(f"{name} : le modèle d'origine du char n'est plus dans le fichier Blender, il sera invisible dans le jeu. "
                            f"S'il a été effacé par erreur, annule dans Blender ou recommence depuis un nouvel export.")
            e["meshes"] = regroup(e["meshes"], arr)
            dst = targets.get(name)
            if dst is None:
                report.warn(f"{name} n'existe pas dans le style cible : pièce ignorée.")
                continue
            if dst["fallback"]:
                report.warn(f"{name} : le style cible partage cette pièce avec le char de base, les deux seront modifiés.")
            files.update(build_part(game, part, e, arr, mats, game.real_name(dst["model"]), bool(opts.get("keep_lods")), report))
            if name == "Hull":
                known = {loc["name"] for loc in locators(model.load(game, part["model"]))}
                extra_exhaust += sorted({loc["name"] for loc in e["locators"] if loc["name"] not in known and re.search("exhau", loc["name"], re.I)})
        if not files:
            raise GameError("Rien à exporter : aucune des pièces choisies n'est présente dans le fichier.")
        files.update(mats.files)
    files.update(vehicle_xml(catalog, tank_id, opts, extra_exhaust, sel, report))
    progress(0.9, "Contrôle des fichiers")
    verify(files)
    return {"files": files, "warnings": report.warnings, "fixes": report.fixes, "project": project["label"], "tank": tag, "target_skin": target_skin}
