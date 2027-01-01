"""WoT -> Blender : crée un dossier de projet (textures, .blend, .fbx, .glb, project.json)."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import __version__, blender, model, split, textures
from .catalog import Catalog
from .gamefiles import GameError, GameFiles
from .mods import ModFiles, model_files

SWAP = np.array([[1, 0, 0, 0], [0, 0, 1, 0], [0, 1, 0, 0], [0, 0, 0, 1]], float)


def to_blender(v: np.ndarray) -> np.ndarray:
    return v[..., [0, 2, 1]]


def sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def weld(mesh: model.Mesh) -> dict[str, np.ndarray]:
    """Recolle les sommets dupliqués par le moteur : maillage propre et modifiable, UV et normales par coin."""
    key = [np.round(mesh.pos * 1e5).astype(np.int64)]
    if mesh.bone_idx is not None:
        q = np.round(mesh.bone_w * 255).astype(np.int64)
        key += [np.where(q > 0, mesh.bone_idx, 0), q]
    _, first, inv = np.unique(np.concatenate(key, 1), axis=0, return_index=True, return_inverse=True)
    inv = inv.reshape(-1)
    tris = inv[mesh.tris]
    corner = mesh.tris
    good = (tris[:, 0] != tris[:, 1]) & (tris[:, 1] != tris[:, 2]) & (tris[:, 0] != tris[:, 2])
    tris, corner, tmat = tris[good], corner[good], mesh.tri_mat[good]
    src = first
    # Faces superposées (recto/verso) : Blender n'accepte pas deux faces sur les mêmes sommets.
    _, keep = np.unique(np.sort(tris, 1), axis=0, return_index=True)
    dup = np.ones(len(tris), bool)
    dup[keep] = False
    if dup.any():
        n = int(dup.sum())
        new = len(src) + np.arange(n * 3).reshape(-1, 3)
        src = np.concatenate([src, src[tris[dup]].reshape(-1)])
        tris = tris.copy()
        tris[dup] = new
    # Le changement de repère inverse l'orientation : on retourne les triangles.
    tris, corner = tris[:, ::-1], corner[:, ::-1]
    flat = corner.reshape(-1)
    out = {"pos": to_blender(mesh.pos[src]), "tri": tris, "mat": tmat, "nrm": to_blender(mesh.normal[flat]),
           "uv": np.stack([mesh.uv[flat, 0], 1 - mesh.uv[flat, 1]], 1)}
    if mesh.uv2 is not None and len(mesh.uv2) == len(mesh.pos):
        out["uv2"] = np.stack([mesh.uv2[flat, 0], 1 - mesh.uv2[flat, 1]], 1)
    if mesh.colour is not None and len(mesh.colour) == len(mesh.pos):
        out["col"] = mesh.colour[flat].astype(np.float32) / 255
    if mesh.bone_idx is not None:
        out["bi"], out["bw"] = mesh.bone_idx[src], mesh.bone_w[src]
    return out


def bone_head(m: model.Model, bone: str) -> np.ndarray:
    node = m.nodes.get(bone)
    if node is None:
        return np.zeros(3)
    if bone.endswith("_BlendBone") and node.parent in m.nodes:
        node = m.nodes[node.parent]
    return node.world[3, :3]


def locators(m: model.Model) -> list[dict]:
    return [{"name": n.name, "matrix": (SWAP @ n.world.T @ SWAP).tolist()} for n in m.nodes.values() if n.name.startswith("HP_")]


class MaterialDB:
    """Mémoire de tous les matériaux exportés : permet de retrouver leurs réglages depuis un simple nom (FBX)."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            self.data = {}

    def name_for(self, mat: dict) -> str:
        tex = model.textures(mat)
        am = os.path.basename(tex.get("diffuseMap", "")).rsplit(".", 1)[0]
        am = re.sub(r"_AM$", "", am)
        name = re.sub(r"[^\w\-]", "_", f"{am}__{mat['identifier']}" if am else mat["identifier"] or "material")[:52]
        digest = sha1(json.dumps(mat, sort_keys=True).encode())[:5]
        known = self.data.get(name)
        if known is not None and known != mat:
            name = f"{name}_{digest}"
        self.data[name] = mat
        return name

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data), "utf-8")
        tmp.replace(self.path)


def safe_name(s: str) -> str:
    """Nom ASCII : le moteur du jeu ne gère pas les accents dans les chemins."""
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^\w\-]+", "_", s).strip("_") or "objet"


def export(game: GameFiles, catalog: Catalog, db: MaterialDB, blender_exe: str | None, workspace: Path, sel: dict,
           formats: list[str], hd: bool = True, progress=lambda *_: None, effects: dict | None = None,
           separate: bool = True) -> dict:
    """`sel` : tank_id, chassis, turret, gun, skin, state, segments. `game` peut être un ModFiles (char déjà modifié) :
    `separate` fait de chaque pièce ajoutée par le mod, ou de chaque équipement du char du jeu, un objet à part."""
    mod = game if isinstance(game, ModFiles) else None
    formats = [f for f in formats if f in ("blend", "fbx", "glb")]
    if not formats:
        raise GameError("Choisis au moins un format (.blend, .fbx ou .glb).")
    parts = catalog.resolve(**sel)
    tank = catalog.tanks[sel["tank_id"]]
    skin, state = sel.get("skin", "default"), sel.get("state", "undamaged")
    label = safe_name(tank["tag"] + ("" if skin == "default" else f"-{skin}") + ("" if state == "undamaged" else "-epave") + ("-mod" if mod else ""))
    folder, n = workspace / label, 2
    while folder.exists():  # ne jamais écraser un travail en cours
        folder, n = workspace / f"{label}_{n}", n + 1
    tex_dir = folder / "textures"
    tex_dir.mkdir(parents=True)

    arrays, job_parts, materials, tex_jobs, warnings = {}, [], {}, {}, []
    proj_parts = []
    added = 0
    keep: set[str] = set()
    for i, p in enumerate(parts):
        progress(0.05 + 0.25 * i / len(parts), f"Lecture de {p['part']}")
        try:
            m = model.load(game, p["model"])
        except (GameError, ValueError) as exc:
            warnings.append(f"{p['part']} ignoré : {exc}")
            continue
        meshes, bones = [], []
        todo = [(mesh, False, "") for mesh in m.meshes]
        if separate and not mod:
            todo = split.split_game(p["part"], m.meshes)
        elif separate:
            progress(0.05 + 0.25 * i / len(parts), f"Séparation des pièces de {p['part']}")
            try:
                originals = model.load(mod.base, p["model"]).meshes
            except (GameError, ValueError):
                originals = []
            todo = split.split(p["part"], m.meshes, originals)
        for mesh, piece, origin in todo:
            added += piece
            key = f"g{len(job_parts)}_{len(meshes)}"
            for k, v in weld(mesh).items():
                arrays[f"{key}_{k}"] = v
            names = []
            for mat in mesh.materials:
                name = db.name_for(mat)
                names.append(name)
                if name not in materials:
                    images = {}
                    for slot, path in model.textures(mat).items():
                        if slot not in textures.ROLES:
                            continue
                        src = textures.best_path(game, path, hd)
                        if src is None:
                            warnings.append(f"Texture absente du jeu : {path}")
                            continue
                        png = tex_jobs.get(path.lower())
                        if png is None:
                            png = os.path.basename(path)[:-4] + ".png"
                            taken = {t["png"].lower() for t in tex_jobs.values()}
                            if png.lower() in taken:
                                png = f"{png[:-4]}_{sha1(path.lower().encode())[:5]}.png"
                            png = {"png": png, "game": path, "src": src, "role": textures.ROLES[slot]}
                            tex_jobs[path.lower()] = png
                        images[slot] = png["png"]
                    alpha = any(x[0] == "alphaTestEnable" and x[2] == "true" for x in mat["props"])
                    materials[name] = {"name": name, "identifier": mat["identifier"], "fx": mat["fx"], "props": mat["props"],
                                       "images": images, "alpha_test": alpha}
            bones += [b for b in mesh.bones if b not in bones]
            meshes.append({"key": key, "name": safe_name(mesh.name if mesh.name else p["part"]), "materials": names, "bones": mesh.bones,
                           "piece": piece, "origin": safe_name(origin) if origin else ""})
        job_parts.append({"part": p["part"], "offset": to_blender(np.array(p["offset"], float)).tolist(), "meshes": meshes,
                          "bones": [{"name": b, "head": to_blender(bone_head(m, b)).tolist()} for b in bones], "locators": locators(m)})
        proj_parts.append(p)
        if mod:
            keep |= model_files(mod, p["model"])
        if p["fallback"]:
            warnings.append(f"{p['part']} : ce style réutilise la pièce du char de base. La modifier changera aussi le char de base.")
    if not job_parts:
        raise GameError("Aucune pièce lisible pour ce char.")

    progress(0.35, f"Conversion de {len(tex_jobs)} textures")

    def convert(t):
        data = textures.dds_to_png(game.read(t["src"]))
        (tex_dir / t["png"]).write_bytes(data)
        return t["png"], {"game": t["game"], "role": t["role"], "sha1": sha1(data)}
    with ThreadPoolExecutor(min(6, os.cpu_count() or 2)) as pool:
        manifest = dict(pool.map(convert, tex_jobs.values()))

    # Le mod d'origine peut être remplacé ou supprimé ensuite : le projet garde sa propre copie.
    dark = [os.path.basename(p) for p in sorted(keep) if p.endswith("_am.dds") and mod.base.exists(p) and mod.changed(p)
            and textures.darkened(mod.read(p), mod.base.read(p))]
    if dark:
        warnings.append(f"{len(dark)} textures de ce mod sont celles du jeu, mais assombries par l'outil qui l'a créé : {', '.join(dark)}.")
    for path in sorted(keep):
        dst = folder / "source" / mod.names[path]
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(mod.read(path))
    pid = uuid.uuid4().hex[:12]
    project = {"id": pid, "version": 1, "app": __version__, "label": folder.name, "tank": tank, "selection": sel, "parts": proj_parts,
               "textures": manifest, "materials": {k: {"identifier": v["identifier"], "fx": v["fx"], "props": v["props"]} for k, v in materials.items()},
               "game_version": game.version, "realm": game.realm, "source": str(mod.path) if mod else None, "effects": effects or {}}
    (folder / "project.json").write_text(json.dumps(project, ensure_ascii=False, indent=1), "utf-8")
    db.save()
    progress(0.6, "Création de la scène dans Blender")
    outputs = {f: str(folder / f"{label}.{f}") for f in formats}
    with tempfile.TemporaryDirectory(prefix="wotexp_") as tmp:
        npz = os.path.join(tmp, "arrays.npz")
        np.savez(npz, **arrays)
        blender.run(blender_exe, {"action": "build", "arrays": npz, "textures": str(tex_dir), "project_id": pid,
                                  "materials": materials, "parts": job_parts, "outputs": outputs})
    missing = [f for f, path in outputs.items() if not Path(path).is_file()]
    if missing:
        raise GameError(f"Blender n'a pas produit : {', '.join(missing)}")
    progress(1, "Terminé")
    return {"folder": str(folder), "files": outputs, "warnings": sorted(set(warnings)), "textures": len(manifest), "pieces": added}


def load_project(folder: Path) -> dict:
    try:
        return json.loads((folder / "project.json").read_text("utf-8"))
    except (OSError, ValueError):
        raise GameError(f"project.json est introuvable ou illisible dans {folder}. Garde le fichier Blender dans le dossier créé par l'application.") from None
