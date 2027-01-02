"""Petit serveur HTTP local qui relie l'interface web aux fonctions de l'application."""
from __future__ import annotations

import io
import json
import mimetypes
import os
import re
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import numpy as np
from PIL import Image, ImageOps

from . import __version__, blender, exporter, icons, importer, install, mods, model, textures
from .catalog import CLASSES, NATIONS, STATES, Catalog
from .gamefiles import GameError, GameFiles

DATA_DIR = Path(os.environ.get("WOTEXPORTER_DATA") or Path.home() / ".wotexporter")
DEFAULT_GAMES = [r"C:\Games\World_of_Tanks_EU", r"C:\Games\World_of_Tanks_NA", r"C:\Games\World_of_Tanks_ASIA", r"C:\Games\World_of_Tanks",
                 r"C:\Games\World_of_Tanks_CN", r"C:\Games\World_of_Tanks_RU", r"C:\Games\Tanki", r"C:\Games\Mir_tankov"]


def web_dir() -> Path:
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent)) / "wotexporter" / "web"


def documents() -> Path:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            return Path(os.path.expandvars(winreg.QueryValueEx(k, "Personal")[0]))
    except (ImportError, OSError):
        return Path.home() / "Documents"


class App:
    def __init__(self):
        self.lock = threading.Lock()
        self.cfg_path = DATA_DIR / "config.json"
        try:
            self.cfg = json.loads(self.cfg_path.read_text("utf-8"))
        except (OSError, ValueError):
            self.cfg = {}
        self.game: GameFiles | None = None
        self.catalog: Catalog | None = None
        self.db = exporter.MaterialDB(DATA_DIR / "materials.json")
        self.installs = install.Installs(DATA_DIR)
        self.job = {"running": False, "progress": 0, "message": "", "result": None, "error": None, "kind": ""}
        self.built: dict | None = None
        self.looks: dict[str, mods.BuiltFiles] = {}  # aperçus affichables : « @look » et « @built »
        self.last: tuple | None = None  # dernière conversion : (signature, résultat)
        self.convert_lock = threading.Lock()
        self.mods: dict[str, mods.ModFiles] = {}
        self.window = None

    # -- réglages -----------------------------------------------------------
    def save_cfg(self) -> None:
        self.cfg_path.parent.mkdir(parents=True, exist_ok=True)
        self.cfg_path.write_text(json.dumps(self.cfg, ensure_ascii=False, indent=1), "utf-8")

    @property
    def workspace(self) -> Path:
        if self.cfg.get("workspace"):
            return Path(self.cfg["workspace"])
        old = documents() / "WOT Exporter"  # ancien nom de l'application : les projets existants restent visibles
        return old if old.is_dir() else documents() / "Tanky Exporter WoT"

    @property
    def blender(self) -> str | None:
        p = self.cfg.get("blender")
        return p if p and Path(p).is_file() else blender.find()

    def state(self) -> dict:
        g = self.game
        return {"version": __version__, "game": str(g.root) if g else None, "gameVersion": g.version if g else None, "realm": g.realm if g else None,
                "resMods": str(g.res_mods) if g else None, "blender": self.blender, "workspace": str(self.workspace),
                "suggested": self.cfg.get("game") or next((p for p in DEFAULT_GAMES if Path(p, "res", "packages").is_dir()), ""),
                "ui": {"panel": 340, "wgpdc": True, **self.cfg.get("ui", {}), "background": self.background.is_file()},
                "nations": NATIONS, "classes": CLASSES, "states": STATES}

    # -- tâches longues -----------------------------------------------------
    def start(self, kind: str, fn) -> dict:
        with self.lock:
            if self.job["running"]:
                raise GameError("Une opération est déjà en cours.")
            self.job = {"running": True, "progress": 0, "message": "Démarrage", "result": None, "error": None, "kind": kind}
        job = self.job

        def progress(p, msg=""):
            job["progress"], job["message"] = round(float(p), 3), msg

        def run():
            try:
                job["result"] = fn(progress)
            except GameError as exc:
                job["error"] = str(exc)
            except PermissionError as exc:
                job["error"] = f"Accès refusé à {exc.filename}. Ferme le jeu et Blender, puis réessaie."
            except Exception as exc:  # affiché tel quel : sans cela l'utilisateur n'aurait aucune piste
                traceback.print_exc()
                job["error"] = f"Erreur inattendue : {exc}\n{traceback.format_exc(limit=-3)}"
            finally:
                job["running"] = False
        threading.Thread(target=run, daemon=True).start()
        return {"started": True}

    # -- API ----------------------------------------------------------------
    def api_state(self, _):
        return self.state()

    def api_job(self, _):
        return self.job

    def api_open(self, a):
        path = a.get("path", "").strip().strip('"')

        def work(progress):
            game = GameFiles(path, DATA_DIR, progress)
            progress(0.95, "Lecture des chars")
            self.catalog, self.game = Catalog(game), game
            self.mods, self.looks, self.built, self.last = {}, {}, None, None
            self.cfg["game"] = path
            self.save_cfg()
            return self.state()
        return self.start("open", work)

    def _need(self) -> tuple[GameFiles, Catalog]:
        if not self.game or not self.catalog:
            raise GameError("Ouvre d'abord le dossier du jeu.")
        return self.game, self.catalog

    def api_tanks(self, _):
        return sorted(self._need()[1].tanks.values(), key=lambda t: (t["tier"], t["name"]))

    def api_skins(self, _):
        """Nombre de styles 3D par char. Long la première fois, puis gardé tant que le jeu ne change pas."""
        game, catalog = self._need()
        path, key = DATA_DIR / "skins.json", f"{game.root}|{game.realm}|{game.version}|{len(catalog.tanks)}"
        try:
            saved = json.loads(path.read_text("utf-8"))
            if saved["key"] == key:
                return saved["skins"]
        except (OSError, ValueError, KeyError, TypeError):
            pass
        skins = catalog.skin_counts()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"key": key, "skins": skins}), "utf-8")
        return skins

    def api_ui(self, a):
        """Préférences d'affichage."""
        ui = self.cfg.setdefault("ui", {})
        if "panel" in a:
            ui["panel"] = max(290, min(900, int(a["panel"])))
        if "wgpdc" in a:
            ui["wgpdc"] = bool(a["wgpdc"])
        if "light" in a:
            x = a["light"]
            ui["light"] = {"preset": str(x["preset"])[:30], "az": int(x["az"]) % 360, "el": max(0, min(90, int(x["el"]))),
                           "power": max(20, min(300, int(x.get("power", 100))))}
        if "theme" in a:
            x = a["theme"]
            colours = {k: str(x[k]).lower() for k in ("bg", "panel", "text", "accent")}
            if not all(re.fullmatch(r"#[0-9a-f]{6}", c) for c in colours.values()):
                raise GameError("Couleur illisible.")
            ui["theme"] = {**colours, "opacity": max(0, min(100, int(x["opacity"])))}
        self.save_cfg()
        return {"ok": True}

    @property
    def background(self) -> Path:
        return DATA_DIR / "fond.jpg"

    def api_background(self, a):
        """Image de fond : une copie réduite est gardée, l'originale peut être déplacée ou supprimée ensuite."""
        if a.get("remove"):
            self.background.unlink(missing_ok=True)
            return {"ok": True}
        try:
            with Image.open(a["path"]) as src:
                im = ImageOps.exif_transpose(src).convert("RGB")
        except (OSError, ValueError, Image.DecompressionBombError) as exc:
            raise GameError("Cette image est illisible. Choisis un fichier PNG, JPG, WEBP ou BMP.") from exc
        im.thumbnail((2560, 1600))
        self.background.parent.mkdir(parents=True, exist_ok=True)
        im.save(self.background, "JPEG", quality=88)
        return {"ok": True}

    def api_icon(self, a):
        """Installe les icônes d'un char dans res_mods, avec sauvegarde comme un mod."""
        game, catalog = self._need()
        tank = catalog.tanks.get(a["tank_id"])
        if tank is None:
            raise GameError("Char inconnu.")
        rel = icons.paths(tank, icons.game_names(game))
        files = {rel[s]: icons.png(a["images"][s], s) for s in icons.SIZES}
        r = self.installs.install(game, f"Icone {exporter.safe_name(tank['tag'])}", files)
        return {**r, "folder": str(game.res_mods.joinpath(*icons.ROOT.strip("/").split("/"))), "files": sorted(files)}

    def api_capture(self, a):
        """Enregistre une capture de l'aperçu dans le dossier de travail."""
        data = icons.png(a["image"])
        folder = self.workspace / "captures"
        folder.mkdir(parents=True, exist_ok=True)
        base, n = f"{exporter.safe_name(a.get('name') or 'capture')}_{time.strftime('%Y%m%d-%H%M%S')}", 1
        path = folder / f"{base}.png"
        while path.exists():
            n += 1
            path = folder / f"{base}_{n}.png"
        path.write_bytes(data)
        return {"path": str(path)}

    def _source(self, source: str | None) -> tuple:
        """(fichiers, catalogue) du jeu, ou du mod choisi s'il y en a un."""
        game, catalog = self._need()
        if not source:
            return game, catalog
        mod = self.looks.get(source) if source.startswith("@") else self.mods.get(source)
        if mod is None:
            raise GameError("Ce mod n'est plus disponible : actualise la liste.")
        return mod, mods.catalog_for(catalog, mod)

    def api_tank(self, a):
        return self._source(a.get("source"))[1].detail(a["id"])

    def api_modded(self, a):
        """Chars déjà modifiés d'un seul emplacement : res_mods, mods ou added. Les autres ne sont pas lus."""
        game, _c = self._need()
        where = a.get("where") or "res_mods"

        def work(progress):
            opened, out = {}, []
            sources = mods.find_sources(game, self.cfg.get("mod_sources", []), where)
            for i, s in enumerate(sources):
                progress(i / max(1, len(sources)), f"Lecture de {s['name']}")
                try:
                    mod = mods.ModFiles(game, s["path"])
                    found, unknown = mods.scan(self.catalog, mod)
                    opened[s["path"]] = mod
                    out.append({**s, "tanks": found, "unknown": unknown, "error": None})
                except (GameError, OSError) as exc:
                    out.append({**s, "tanks": [], "unknown": [], "error": str(exc)})
            self.mods = {**self.mods, **opened}
            return [s for s in out if s["tanks"] or s["unknown"] or s["error"] or s["added"]]
        return self.start("modded", work)

    def api_mod_source(self, a):
        """Ajoute ou retire un emplacement de la liste. Ne touche à aucun fichier de mod."""
        path, items = (a.get("path") or "").strip().strip('"'), list(self.cfg.get("mod_sources", []))
        if a.get("remove"):
            items = [p for p in items if p != path]
        else:
            if not Path(path).is_dir() and not (Path(path).is_file() and path.lower().endswith((".wotmod", ".zip"))):
                raise GameError("Choisis un dossier, un .wotmod ou un .zip.")
            path = str(Path(path))
            items += [path] if path not in items else []
        self.cfg["mod_sources"] = items
        self.save_cfg()
        return {"ok": True}

    def api_effects(self, _):
        return self._need()[1].effects()

    @staticmethod
    def _sel(a: dict) -> dict:
        s = {k: str(a.get(k) or "") for k in ("tank_id", "chassis", "turret", "gun")}
        return {**s, "skin": a.get("skin") or "default", "state": a.get("state") or "undamaged", "segments": bool(a.get("segments"))}

    def scene(self, sel: dict, source: str | None = None) -> bytes:
        """Scène binaire pour le viewer : en-tête JSON puis tableaux bruts alignés."""
        game, catalog = self._source(source)
        blobs, pos, parts, mats, errors = [], 0, [], {}, []

        def blob(arr):
            nonlocal pos
            raw = arr.tobytes()
            blobs.append(raw + b"\0" * (-len(raw) % 4))
            at, pos = pos, pos + len(blobs[-1])
            return [at, int(arr.size)]
        for p in catalog.resolve(**sel):
            try:
                m = model.load(game, p["model"])
            except (GameError, ValueError) as exc:
                errors.append(f"{p['part']} : {exc}")
                continue
            meshes = []
            for x in m.meshes:
                flip = np.array([1, 1, -1], np.float32)
                order = np.argsort(x.tri_mat, kind="stable")
                groups, start = [], 0
                for i, mat in enumerate(x.materials):
                    n = int((x.tri_mat == i).sum())
                    tex = model.textures(mat)
                    key = mat["identifier"] + "|" + tex.get("diffuseMap", "")
                    props = {q[0]: q[2] for q in mat["props"] if q[1] in ("Bool", "Int", "Float")}
                    mats[key] = {"identifier": mat["identifier"], "fx": os.path.basename(mat["fx"]), "textures": tex,
                                 "alphaTest": props.get("alphaTestEnable") == "true", "doubleSided": props.get("doubleSided") == "true"}
                    groups.append([start * 3, n * 3, key])
                    start += n
                meshes.append({"name": x.name, "pos": blob((x.pos * flip).astype("<f4")), "nrm": blob((x.normal * flip).astype("<f4")),
                               "uv": blob(x.uv.astype("<f4")), "idx": blob(x.tris[order][:, ::-1].astype("<u4")), "groups": groups,
                               "tris": len(x.tris), "verts": len(x.pos)})
            ox, oy, oz = p["offset"]
            hps = [{"name": n.name, "pos": [round(float(v), 4) for v in (n.world[3, 0], n.world[3, 1], -n.world[3, 2])]} for n in m.nodes.values() if n.name.startswith("HP_")]
            parts.append({"part": p["part"], "model": p["model"], "fallback": p["fallback"], "offset": [ox, oy, -oz], "meshes": meshes, "locators": hps})
        head = json.dumps({"parts": parts, "materials": mats, "errors": errors}).encode()
        head += b" " * (-len(head) % 4)
        return struct.pack("<I", len(head)) + head + b"".join(blobs)

    def texture(self, path: str, source: str | None = None, flat: bool = False) -> bytes:
        """DDS brut pour le GPU, ou PNG opaque si `flat` : les canaux alpha du jeu ne sont pas de la transparence."""
        game, _ = self._source(source)
        src = textures.best_path(game, path, False)
        if src is None:
            raise GameError(f"Texture absente : {path}")
        data = game.read(src)
        if not flat:
            return data
        im, out = textures.decode(data).convert("RGB"), io.BytesIO()
        im.thumbnail((2048, 2048))
        im.save(out, "PNG", compress_level=1)
        return out.getvalue()

    def api_export(self, a):
        game, catalog = self._source(a.get("source"))
        sel, formats, hd = self._sel(a), list(a.get("formats") or ["blend"]), bool(a.get("hd", True))
        fx = mods.effects(self.catalog, catalog, sel) if a.get("source") else {}
        return self.start("export", lambda pr: exporter.export(game, catalog, self.db, self.blender, self.workspace, sel, formats, hd, pr, fx,
                                                                  bool(a.get("split", True))))

    def api_projects(self, _):
        out = []
        if self.workspace.is_dir():
            for f in self.workspace.glob("*/project.json"):
                if f.parent.name.endswith(".copie"):
                    continue
                try:
                    p = json.loads(f.read_text("utf-8"))
                    files = sorted((x for x in f.parent.iterdir() if x.suffix.lower() in (".blend", ".fbx", ".glb", ".gltf")), key=lambda x: -x.stat().st_mtime)
                    out.append({"folder": str(f.parent), "label": f.parent.name, "tank": p["tank"], "selection": p["selection"], "parts": [q["part"] for q in p["parts"]],
                                "source": p.get("source"), "effects": p.get("effects") or {},
                                "files": [{"path": str(x), "name": x.name, "mtime": x.stat().st_mtime} for x in files],
                                "mtime": max([x.stat().st_mtime for x in files] or [f.stat().st_mtime])})
                except (OSError, ValueError, KeyError):
                    continue
        return sorted(out, key=lambda p: -p["mtime"])

    def _convert(self, a: dict, progress=lambda *_: None) -> tuple[dict, dict]:
        """(résultat, modèle à afficher). Le même fichier avec les mêmes options n'est converti qu'une fois."""
        game, catalog = self._need()
        source = Path(a["file"])
        if not source.is_file():
            raise GameError(f"Fichier introuvable : {source}")
        opts = {k: a.get(k) for k in ("target_skin", "parts", "keep_lods", "gunEffect", "exhaust")}
        with self.convert_lock:
            stamps = [(f.name, f.stat().st_mtime_ns, f.stat().st_size) for f in (source, *sorted((source.parent / "textures").glob("*")))]
            sign = (str(source), json.dumps(opts, sort_keys=True), stamps)
            if self.last is None or self.last[0] != sign:
                self.last = (sign, importer.convert(game, catalog, self.db, self.blender, source, opts, progress))
            r = self.last[1]
        sel = exporter.load_project(source.parent)["selection"]
        return r, {**sel, "segments": False, "skin": r["target_skin"]}

    def api_look(self, a):
        """Aperçu du char tel qu'il sera dans le jeu. N'écrit rien et ne change pas ce qui sera installé."""
        r, sel = self._convert(a)
        self.looks["@look"] = mods.BuiltFiles(self.game, r["files"])
        return {"sel": sel, "source": "@look", "warnings": r["warnings"]}

    def api_convert(self, a):
        self._need()

        def work(progress):
            r, sel = self._convert(a, progress)
            self.built = r
            self.looks["@built"] = mods.BuiltFiles(self.game, r["files"])
            return {**{k: v for k, v in r.items() if k != "files"}, "sel": sel, "source": "@built",
                    "files": [{"path": k, "size": len(v)} for k, v in sorted(r["files"].items())]}
        return self.start("convert", work)

    def api_preview(self, a):
        data = (self.built or {}).get("files", {}).get(a["path"])
        if data is None:
            raise GameError("Ce fichier n'est plus disponible : relance la conversion.")
        if not a["path"].endswith((".xml", ".model", ".visual_processed")):
            raise GameError("Ce fichier est binaire.")
        return {"text": data.decode("utf-8")}

    def api_install(self, a):
        game, _c = self._need()
        if not self.built:
            raise GameError("Lance d'abord la conversion.")
        b = self.built
        r = self.installs.install(game, b["project"], b["files"])
        mine = [p for p in sorted(b["files"]) if p.lower().startswith("vehicles/")]  # un mod contient aussi des textures d'autres chars
        first = next((p for p in mine if p.split("/")[2] == b["tank"]), mine[0] if mine else "")
        r["folder"] = str(game.res_mods.joinpath(*first.split("/")[:3]))
        r["wgpdc"] = install.delete_wgpdc(game.root) if a.get("wgpdc") else "kept"
        return r

    def api_wotmod(self, a):
        if not self.built:
            raise GameError("Lance d'abord la conversion.")
        name = exporter.safe_name(a.get("name") or self.built["project"])
        path = self.workspace / "mods" / f"{name}.wotmod"
        install.write_wotmod(path, self.built["files"], name)
        return {"path": str(path)}

    def api_installs(self, _):
        return [{"id": i["id"], "name": i["name"], "date": i["date"], "root": i["root"], "count": len(i["files"])} for i in reversed(self.installs.items)]

    def api_uninstall(self, a):
        return self.installs.uninstall(a["id"])

    @staticmethod
    def _check_workspace(path: str) -> None:
        """Refuse tout de suite un dossier inutilisable, plutôt qu'au milieu d'un export."""
        p = Path(path)
        if not p.is_absolute():
            raise GameError(r"Indique un chemin complet, par exemple D:\Blender\Tanky Exporter WoT.")
        try:
            p.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=p):
                pass
        except OSError as exc:
            raise GameError(f"Impossible d'écrire dans « {path} ». Vérifie que le disque est branché et que tu as le droit d'y écrire.") from exc

    def _projects_in(self, folder: Path) -> list[Path]:
        return sorted(f.parent for f in folder.glob("*/project.json")) if folder.is_dir() else []

    def api_copy_projects(self, a):
        """Copie les projets d'un ancien dossier de travail. Les originaux ne sont ni modifiés ni supprimés."""
        src, dst = Path(a["from"]), self.workspace
        if str(src) not in self.cfg.get("old_workspaces", []):
            raise GameError("Dossier inconnu.")
        todo = self._projects_in(src)

        def work(progress):
            done, kept = 0, []
            for i, p in enumerate(todo):
                progress(i / max(1, len(todo)), f"Copie de {p.name}")
                if (dst / p.name).exists():
                    kept.append(p.name)  # ne jamais écraser un projet
                    continue
                tmp = dst / f"{p.name}.copie"  # renommé à la fin : une copie interrompue n'apparaît pas comme un projet valide
                shutil.rmtree(tmp, ignore_errors=True)
                shutil.copytree(p, tmp)
                tmp.rename(dst / p.name)
                done += 1
            return {"copied": done, "kept": kept}
        return self.start("copy", work)

    def api_settings(self, a):
        before = self.workspace
        if (a.get("workspace") or "").strip().strip('"'):
            self._check_workspace(a["workspace"].strip().strip('"'))
        for k in ("blender", "workspace"):
            if k in a:
                v = (a[k] or "").strip().strip('"')
                if k == "blender" and v and not (Path(v).is_file() and Path(v).name.lower() == "blender.exe"):
                    raise GameError("Choisis le fichier blender.exe.")
                self.cfg[k] = v
        moved = 0
        if self.workspace != before:
            moved = len(self._projects_in(before))
            old = self.cfg.setdefault("old_workspaces", [])
            if str(before) not in old:
                old.append(str(before))
        self.save_cfg()
        return {**self.state(), "oldWorkspace": str(before), "oldProjects": moved}

    def api_pick(self, a):
        """Boîte de dialogue native."""
        if self.window is None:
            raise GameError("Sélecteur indisponible : saisis le chemin à la main.")
        import webview
        if a.get("kind") == "folder":
            r = self.window.create_file_dialog(webview.FileDialog.FOLDER)
        else:
            types = {"blender": ("Blender (blender.exe)",), "model": ("Fichiers Blender (*.blend;*.fbx;*.glb;*.gltf)",), "mod": ("Mod WoT (*.wotmod;*.zip)",),
                     "image": ("Images (*.png;*.jpg;*.jpeg;*.webp;*.bmp)",)}[a.get("kind", "model")]
            r = self.window.create_file_dialog(webview.FileDialog.OPEN, file_types=types if a.get("kind") != "blender" else ("Blender (*.exe)",))
        return {"path": (r[0] if isinstance(r, (list, tuple)) else r) if r else ""}

    def api_reveal(self, a):
        p = Path(a["path"])
        allowed = [self.workspace] + ([self.game.res_mods] if self.game else [])
        if not any(p.resolve().is_relative_to(r.resolve()) for r in allowed):
            raise GameError("Chemin non autorisé.")
        while not p.exists() and p != p.parent:
            p = p.parent
        if p.suffix == ".blend" and a.get("open"):
            if not self.blender:
                raise GameError("Blender est introuvable.")
            subprocess.Popen([self.blender, str(p)], creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        else:
            os.startfile(p if p.is_dir() else p.parent)
        return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    app: App
    token = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def _send(self, code: int, body: bytes, ctype: str, cache: bool = False) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (ConnectionError, TimeoutError):
            pass

    def _allowed(self) -> bool:
        """Seule la fenêtre de l'application connaît le jeton : aucun site web ne peut piloter l'outil."""
        host = self.headers.get("Host", "").split(":")[0]
        return host in ("127.0.0.1", "localhost") and secrets.compare_digest(self.headers.get("X-Token", ""), self.token)

    def _run(self, fn) -> None:
        try:
            out = fn()
            if isinstance(out, bytes):
                self._send(200, out, "application/octet-stream")
            else:
                self._send(200, json.dumps(out, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        except (GameError, KeyError, ValueError, OSError) as exc:
            self._send(400, json.dumps({"error": str(exc)}).encode(), "application/json; charset=utf-8")
        except Exception as exc:
            traceback.print_exc()
            self._send(500, json.dumps({"error": f"Erreur inattendue : {exc}"}).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/texture":
            if not self._allowed():
                return self._send(403, b"{}", "application/json")
            q = parse_qs(url.query)
            return self._run(lambda: self.app.texture(q["p"][0], q.get("s", [""])[0], "flat" in q))
        if url.path == "/background":
            if not self._allowed():
                return self._send(403, b"{}", "application/json")
            return self._run(self.app.background.read_bytes)
        root = web_dir().resolve()
        f = (root / (unquote(url.path).lstrip("/") or "index.html")).resolve()
        if not f.is_relative_to(root) or not f.is_file():
            return self._send(404, b"", "text/plain")
        ctype = {".js": "text/javascript", ".css": "text/css", ".html": "text/html"}.get(f.suffix) or mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        self._send(200, f.read_bytes(), ctype + ("; charset=utf-8" if ctype.startswith("text") else ""))

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(min(n, (64 if self._allowed() else 1) << 20))  # les captures d'écran passent par ici
        if not self._allowed():
            return self._send(403, b'{"error":"refus"}', "application/json")
        name = urlsplit(self.path).path.removeprefix("/api/")
        args = json.loads(raw or b"{}")
        if name == "scene":
            return self._run(lambda: self.app.scene(self.app._sel(args), args.get("source")))
        fn = getattr(self.app, "api_" + name, None)
        if fn is None:
            return self._send(404, b'{"error":"inconnu"}', "application/json")
        self._run(lambda: fn(args))


def serve(port: int = 0) -> tuple[App, ThreadingHTTPServer, str]:
    app = App()
    token = os.environ.get("WOTEXPORTER_TOKEN") or secrets.token_urlsafe(24)
    handler = type("H", (Handler,), {"app": app, "token": token})
    srv = ThreadingHTTPServer(("127.0.0.1", port), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return app, srv, f"http://127.0.0.1:{srv.server_port}/#t={token}"
