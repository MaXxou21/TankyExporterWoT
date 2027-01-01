"""Écriture du résultat : res_mods (avec sauvegarde et désinstallation) ou archive .wotmod."""
from __future__ import annotations

import hashlib
import json
import shutil
import time
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

from .gamefiles import GameError, GameFiles


def _sha(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


class Installs:
    """Journal des mods installés, pour pouvoir revenir exactement à l'état précédent."""

    def __init__(self, data_dir: Path):
        self.path = data_dir / "installs.json"
        self.backups = data_dir / "sauvegardes"
        try:
            self.items: list[dict] = json.loads(self.path.read_text("utf-8"))
        except (OSError, ValueError):
            self.items = []

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(self.path)

    def install(self, game: GameFiles, name: str, files: dict[str, bytes]) -> dict:
        """Une réinstallation du même projet remplace la précédente (fichiers périmés retirés)."""
        previous = next((i for i in self.items if i["name"] == name and i["root"] == str(game.res_mods)), None)
        paths = {rel: game.mod_path(rel) for rel in files}
        stamp = time.strftime("%Y%m%d-%H%M%S")
        bdir = self.backups / f"{stamp}_{name}"
        entry = {"id": f"{stamp}_{name}", "name": name, "root": str(game.res_mods), "date": time.strftime("%d/%m/%Y %H:%M"), "files": {}}
        old = previous["files"] if previous else {}
        for rel, target in paths.items():
            backup = old.get(rel, {}).get("backup")
            if target.is_file():
                cur = target.read_bytes()
                if _sha(cur) != old.get(rel, {}).get("sha1") and _sha(cur) != _sha(files[rel]):
                    b = bdir / rel
                    b.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, b)
                    backup = str(b)
            entry["files"][rel] = {"sha1": _sha(files[rel]), "backup": backup}
        # Le journal est écrit avant les fichiers : une interruption reste réversible.
        self.items = [i for i in self.items if i is not previous] + [entry]
        self._save()
        for rel, target in paths.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(files[rel])
        if previous:
            self._remove({**previous, "files": {k: v for k, v in old.items() if k not in files}})
        return {"id": entry["id"], "root": entry["root"], "backups": sum(1 for f in entry["files"].values() if f["backup"])}

    @staticmethod
    def _remove(entry: dict) -> tuple[int, list[str]]:
        root, done, kept = Path(entry["root"]), 0, []
        for rel, info in entry["files"].items():
            f = root / rel
            if f.is_file():
                if _sha(f.read_bytes()) != info["sha1"]:
                    kept.append(rel)  # modifié depuis : ce n'est plus notre fichier
                    continue
                f.unlink()
                done += 1
            if info.get("backup") and Path(info["backup"]).is_file():
                f.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(info["backup"], f)
            d = f.parent
            while d != root and d.is_dir() and not any(d.iterdir()):
                d.rmdir()
                d = d.parent
        return done, kept

    def uninstall(self, install_id: str) -> dict:
        entry = next((i for i in self.items if i["id"] == install_id), None)
        if entry is None:
            raise GameError("Ce mod n'est plus dans la liste.")
        done, kept = self._remove(entry)
        self.items.remove(entry)
        self._save()
        return {"removed": done, "kept": kept}


def delete_wgpdc(root: Path) -> str:
    """Supprime data.wgpdc à la racine du jeu. Un échec ne remet pas en cause l'installation du mod."""
    f = Path(root) / "data.wgpdc"
    if not f.is_file():
        return "absent"
    try:
        f.unlink()
    except OSError:
        return "locked"
    return "deleted"


def write_wotmod(path: Path, files: dict[str, bytes], name: str, version: str = "1.0.0") -> None:
    """Archive .wotmod : ZIP non compressé, seul format accepté par le client."""
    meta = (f"<root>\n\t<id>wotexporter.{escape(name.lower())}</id>\n\t<version>{escape(version)}</version>\n"
            f"\t<name>{escape(name)}</name>\n\t<description>Créé avec Tanky Exporter WoT</description>\n</root>\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:
        z.writestr("meta.xml", meta)
        dirs = set()
        for rel in sorted(files):
            parts = ("res/" + rel).split("/")
            for i in range(1, len(parts)):
                d = "/".join(parts[:i]) + "/"
                if d not in dirs:
                    dirs.add(d)
                    z.writestr(zipfile.ZipInfo(d, (2024, 1, 1, 0, 0, 0)), b"")
            z.writestr("res/" + rel, files[rel])
    tmp.replace(path)
