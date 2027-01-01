"""Détection et pilotage de Blender en arrière-plan."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from .gamefiles import GameError

MIN_VERSION = (4, 2)


def _version(path: Path) -> tuple[int, ...]:
    m = re.search(r"(\d+)\.(\d+)", path.parent.name)
    return (int(m[1]), int(m[2])) if m else (0, 0)


def find() -> str | None:
    """Blender le plus récent installé sur la machine."""
    found: list[Path] = []
    for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        base = os.environ.get(env)
        if base:
            found += Path(base, "Blender Foundation").glob("*/blender.exe")
            found += Path(base, "Steam", "steamapps", "common", "Blender").glob("blender.exe")
    found += Path(os.environ.get("LOCALAPPDATA", "."), "Programs", "Blender Foundation").glob("*/blender.exe")
    return str(max(set(found), key=_version)) if found else None


def bridge_path() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / "wotexporter" / "blender_bridge.py"


def run(blender: str | None, job: dict, timeout: int = 900) -> dict:
    if not blender or not Path(blender).is_file():
        raise GameError("Blender est introuvable. Indique l'emplacement de blender.exe dans les réglages.")
    with tempfile.TemporaryDirectory(prefix="wotexp_") as tmp:
        job = {**job, "result": os.path.join(tmp, "result.json")}
        job_file = os.path.join(tmp, "job.json")
        Path(job_file).write_text(json.dumps(job), "utf-8")
        cmd = [blender, "--background", "--factory-startup", "--python", str(bridge_path()), "--", job_file]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                                  stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            raise GameError("Blender n'a pas répondu à temps.") from None
        result = Path(job["result"])
        if not result.is_file():
            tail = "\n".join((proc.stdout + "\n" + proc.stderr).strip().splitlines()[-12:])
            raise GameError(f"Blender s'est arrêté sans résultat.\n{tail}")
        data = json.loads(result.read_text("utf-8"))
    if not data["ok"]:
        raise GameError(f"Erreur dans Blender : {data['error']}\n{data.get('trace', '')}")
    return data["result"]
