"""Catalogue des véhicules : nations, tiers, styles 3D, modules, effets."""
from __future__ import annotations

import gettext
import io
import re

from . import bxml
from .bxml import floats, text
from .gamefiles import GameError, GameFiles

NATIONS = {
    "ussr": "URSS", "germany": "Allemagne", "usa": "États-Unis", "china": "Chine", "france": "France",
    "uk": "Royaume-Uni", "japan": "Japon", "czech": "Tchécoslovaquie", "sweden": "Suède",
    "poland": "Pologne", "italy": "Italie",
}
CLASSES = {"lightTank": "Léger", "mediumTank": "Moyen", "heavyTank": "Lourd", "AT-SPG": "Chasseur de chars", "SPG": "Artillerie"}
DEFS = "scripts/item_defs/vehicles/"
STATES = {"undamaged": "Intact", "destroyed": "Épave"}


class Catalog:
    def __init__(self, game: GameFiles):
        self.g = game
        self._mo: dict[str, gettext.GNUTranslations | None] = {}
        self.tanks: dict[str, dict] = {}
        self._load()

    # -- textes -------------------------------------------------------------
    def tr(self, key: str) -> str:
        """Traduit « #domaine:clé » avec les fichiers .mo du client."""
        m = re.match(r"^#([^:]+):(.+)$", key or "")
        if not m:
            return key or ""
        dom, msg = m[1], m[2].strip()
        if dom not in self._mo:
            self._mo[dom] = None
            rel = f"text/lc_messages/{dom}.mo"
            for path in (self.g.root / "res" / rel, self.g.root / "res" / "text" / "LC_MESSAGES" / f"{dom}.mo"):
                if path.is_file():
                    try:
                        self._mo[dom] = gettext.GNUTranslations(io.BytesIO(path.read_bytes()))
                    except (OSError, UnicodeDecodeError, ValueError):
                        pass
                    break
        mo = self._mo[dom]
        return mo.gettext(msg) if mo else msg

    # -- liste --------------------------------------------------------------
    def _load(self) -> None:
        nations = sorted({n.split("/")[3] for n in self.g.list(DEFS, "/list.xml") if n.count("/") == 4})
        for nation in nations:
            for el in self.g.read_xml(f"{DEFS}{nation}/list.xml"):
                level = text(el, "level")
                if not level.isdigit() or not self.g.exists(f"{DEFS}{nation}/{el.tag}.xml"):
                    continue
                tags = text(el, "tags").split()
                name = self.tr(text(el, "userString"))
                short = self.tr(text(el, "shortUserString")) if el.find("shortUserString") is not None else name
                self.tanks[f"{nation}:{el.tag}"] = {
                    "id": f"{nation}:{el.tag}", "tag": el.tag, "nation": nation,
                    "nationName": NATIONS.get(nation, nation.capitalize()), "name": name, "short": short,
                    "tier": int(level), "class": next((c for c in CLASSES if c in tags), ""),
                    "special": any(t in tags for t in ("observer", "event_battles", "bot_hunter", "battle_royale", "fallout"))
                    or "secret" in tags and bool(re.search(r"(_bot|_7x7|_cl|_bob|_fallout|_SH|_IGR|_TU|_training)$", el.tag)),
                }
        if not self.tanks:
            raise GameError("Aucun char trouvé : scripts.pkg est absent ou d'un format inconnu.")

    def xml_path(self, tank_id: str) -> str:
        if tank_id not in self.tanks:
            raise GameError(f"Char inconnu : {tank_id}")
        nation, tag = tank_id.split(":", 1)
        return f"{DEFS}{nation}/{tag}.xml"

    def xml(self, tank_id: str):
        return self.g.read_xml(self.xml_path(tank_id))

    # -- détail -------------------------------------------------------------
    @staticmethod
    def _models(el) -> dict[str, dict[str, str]]:
        """{'default': {'undamaged':…, 'destroyed':…}, '<style>': {…}}"""
        m = el.find("models")
        if m is None:
            return {}
        out = {"default": {s: text(m, s) for s in STATES}}
        for st in m.find("sets") if m.find("sets") is not None else ():
            out[st.tag] = {s: text(st, s) for s in STATES}
        return out

    def detail(self, tank_id: str) -> dict:
        x = self.xml(tank_id)
        info = dict(self.tanks[tank_id])
        hull = x.find("hull")
        tpos = [floats(text(t)) for t in hull.findall("turretPositions/*")] or [[0, 0, 0]]
        info["hull"] = {
            "models": self._models(hull), "turretPosition": tpos[0][:3],
            "exhaust": text(hull, "exhaust/pixie"), "exhaustNodes": text(hull, "exhaust/nodes").split(),
        }
        # variantes de caisse (ex. mode siège, modules de caisse)
        info["chassis"] = []
        for c in x.find("chassis"):
            models = self._models(c)
            if models:
                tracks = self._segments(c)
                info["chassis"].append({"tag": c.tag, "name": self.tr(text(c, "userString")) or c.tag, "models": models,
                                        "hullPosition": (floats(text(c, "hullPosition")) or [0, 0, 0])[:3], "segments": tracks})
        info["turrets"] = []
        for group in (c for c in x if re.fullmatch(r"turrets\d+", c.tag)):
            for t in group:
                guns = []
                gpos = floats(text(t, "gunPosition")) or self._first_floats(t, "gunPosition") or [0, 0, 0]
                for gun in t.find("guns") if t.find("guns") is not None else ():
                    models = self._models(gun)
                    if models:
                        own = floats(text(gun, "gunPosition"))
                        guns.append({"tag": gun.tag, "name": self._gun_name(tank_id, gun), "models": models,
                                     "gunPosition": (own or gpos)[:3], "effects": self._gun_effect(tank_id, gun)})
                models = self._models(t)
                if models:
                    info["turrets"].append({"tag": t.tag, "name": self.tr(text(t, "userString")) or t.tag, "models": models, "guns": guns})
        skins: list[str] = []
        comps = [info["hull"], *info["chassis"], *info["turrets"], *(g for t in info["turrets"] for g in t["guns"])]
        for comp in comps:
            skins += [s for s in comp["models"] if s != "default" and s not in skins]
        info["skins"] = skins
        return info

    def skin_counts(self) -> dict[str, int]:
        """Nombre de styles 3D par char, pour ceux qui en ont au moins un dans les fichiers du jeu."""
        out = {}
        for tank_id in self.tanks:
            try:
                sets: dict[str, list[str]] = {}
                for m in self.xml(tank_id).iter("models"):
                    for st in m.find("sets") if m.find("sets") is not None else ():
                        sets.setdefault(st.tag, []).append(text(st, "undamaged"))
                n = sum(any(p and self.g.exists(p) for p in paths) for paths in sets.values())
            except (GameError, ValueError):
                continue
            if n:
                out[tank_id] = n
        return out

    @staticmethod
    def _first_floats(el, tag: str) -> list[float]:
        for n in el.iter(tag):
            for c in [n, *n]:
                try:
                    v = floats(text(c))
                except ValueError:
                    continue
                if len(v) >= 3:
                    return v
        return []

    def _shared_gun(self, tank_id: str, gun):
        nation = tank_id.split(":")[0]
        path = f"{DEFS}{nation}/components/guns.xml"
        if not hasattr(self, "_guns"):
            self._guns = {}
        if nation not in self._guns:
            self._guns[nation] = self.g.read_xml(path).find("shared") if self.g.exists(path) else None
        shared = self._guns[nation]
        return shared.find(gun.tag) if shared is not None else None

    def _gun_name(self, tank_id: str, gun) -> str:
        name = text(gun, "userString")
        if not name:
            name = text(self._shared_gun(tank_id, gun), "userString")
        return self.tr(name) or gun.tag

    def _gun_effect(self, tank_id: str, gun) -> str:
        return text(gun, "effects") or text(self._shared_gun(tank_id, gun), "effects")

    @staticmethod
    def _segments(chassis) -> dict[str, dict[str, str]]:
        out: dict[str, dict[str, str]] = {}
        pair = chassis.find("splineDesc/trackPair")
        if pair is None:
            pair = chassis.find("splineDesc")
        if pair is None:
            return out

        def grab(el):
            return {k: text(el, k) for k in ("segmentModelLeft", "segmentModelRight", "segment2ModelLeft", "segment2ModelRight") if text(el, k)}
        out["default"] = grab(pair)
        for st in pair.find("modelSets") if pair.find("modelSets") is not None else ():
            out[st.tag] = grab(st)
        return out

    # -- résolution ---------------------------------------------------------
    def resolve(self, tank_id: str, chassis: str = "", turret: str = "", gun: str = "", skin: str = "default",
                state: str = "undamaged", segments: bool = False) -> list[dict]:
        """Liste des pièces à charger : modèle, position assemblée, repli éventuel sur le modèle de base."""
        d = self.detail(tank_id)
        if state not in STATES:
            raise GameError(f"État inconnu : {state}")

        def pick(items, tag, what):
            if not items:
                raise GameError(f"Ce véhicule n'a pas de {what} affichable.")
            return next((i for i in items if i["tag"] == tag), items[-1])

        ch = pick(d["chassis"], chassis, "châssis")
        tu = pick(d["turrets"], turret, "tourelle")
        parts = []

        def add(part, comp, offset):
            m = comp["models"].get(skin) or {}
            path, fallback = m.get(state, ""), False
            if not path or not self.g.exists(path):
                path, fallback = comp["models"]["default"].get(state, ""), skin != "default"
            if path:
                parts.append({"part": part, "model": path, "offset": [round(v, 6) for v in offset], "fallback": fallback})

        hp = ch["hullPosition"]
        tp = [a + b for a, b in zip(hp, d["hull"]["turretPosition"])]
        add("Chassis", ch, [0, 0, 0])
        add("Hull", d["hull"], hp)
        add("Turret", tu, tp)
        if tu["guns"]:
            gu = pick(tu["guns"], gun, "canon")
            add("Gun", gu, [a + b for a, b in zip(tp, gu["gunPosition"])])
        if segments and state == "undamaged" and ch["segments"]:
            seg = {**ch["segments"]["default"], **ch["segments"].get(skin, {})}
            seen = {}
            for key, path in seg.items():
                if path in seen or not self.g.exists(path):
                    continue
                seen[path] = key
                n = len(seen)
                parts.append({"part": f"Track{n}", "model": path, "offset": [2.5 + 0.8 * n, 0.5, 0.0],
                              "fallback": skin != "default" and skin not in ch["segments"]})
        return parts

    # -- effets -------------------------------------------------------------
    def effects(self) -> dict[str, list[str]]:
        guns, exhaust = [], []
        path = f"{DEFS}common/gun_effects.xml"
        if self.g.exists(path):
            guns = sorted(c.tag for c in self.g.read_xml(path) if ":" not in c.tag)
        path = f"{DEFS}common/exhaust_effects.xml"
        if self.g.exists(path):
            exhaust = [c.tag for c in self.g.read_xml(path).iterfind("effects/*") if c.tag != "default"]
        return {"guns": guns, "exhaust": sorted(exhaust)}
