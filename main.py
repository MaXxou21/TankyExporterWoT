"""Point d'entrée de Tanky Exporter WoT.

`--serveur [port]` : serveur seul, sans fenêtre. `--navigateur` : interface dans Edge, sans composant .NET.
"""
import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path


def message(text: str, error: bool = False) -> None:
    """Boîte de dialogue Windows, qui ne dépend d'aucun composant à installer."""
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, text, "Tanky Exporter WoT", 0x10 if error else 0x40)


def unblock() -> None:
    """Retire la marque « vient d'Internet » des fichiers de l'application.

    Windows la pose sur un ZIP téléchargé, et .NET refuse alors de charger la fenêtre.
    """
    if not getattr(sys, "frozen", False):
        return
    for f in Path(sys._MEIPASS).rglob("*"):
        if f.suffix.lower() in (".dll", ".exe", ".pyd"):
            try:
                os.remove(f"{f}:Zone.Identifier")
            except OSError:
                pass  # pas de marque, ou dossier protégé : le repli navigateur prendra le relais


def open_window(app, url: str) -> None:
    import webview
    from webview.platforms import winforms
    if not winforms.is_chromium:
        raise RuntimeError("Microsoft Edge WebView2 est absent.")
    app.window = webview.create_window("Tanky Exporter WoT", url, width=1440, height=900, min_size=(1100, 700), background_color="#14161a")
    webview.start(private_mode=True)


def open_browser(url: str) -> None:
    """Repli : fenêtre Edge sans barre d'adresse, sinon navigateur par défaut. Rend la main à la fermeture."""
    for root in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        edge = Path(os.environ.get(root, ""), "Microsoft", "Edge", "Application", "msedge.exe")
        if edge.is_file():
            with tempfile.TemporaryDirectory(prefix="wotexp_edge_", ignore_cleanup_errors=True) as profile:
                start = time.monotonic()
                subprocess.run([str(edge), f"--app={url}", f"--user-data-dir={profile}", "--no-first-run", "--window-size=1440,900"], check=False)
                if time.monotonic() - start > 5:
                    return
            break
    import webbrowser
    webbrowser.open(url)
    message("Tanky Exporter WoT est ouvert dans ton navigateur.\n\nClique sur OK seulement quand tu as terminé : cela ferme l'application.")


def main() -> None:
    from wotexporter.server import DATA_DIR, serve
    if sys.stdout is None:  # exécutable fenêtré : aucune console, on garde les erreurs dans un fichier
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(DATA_DIR / "journal.txt", "w", encoding="utf-8", buffering=1)
    if "--serveur" in sys.argv:
        i = sys.argv.index("--serveur")
        port = int(sys.argv[i + 1]) if len(sys.argv) > i + 1 else 0
        _, _, url = serve(port)
        print(url, flush=True)
        while True:
            time.sleep(3600)
    unblock()
    app, srv, url = serve()
    try:
        if "--navigateur" in sys.argv:
            raise RuntimeError("Mode navigateur demandé.")
        open_window(app, url)
    except Exception:
        traceback.print_exc()
        app.window = None
        open_browser(url)
    srv.shutdown()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        detail = traceback.format_exc()
        print(detail, file=sys.stderr)
        message(f"L'application n'a pas pu démarrer.\n\n{detail[-1500:]}", error=True)
        sys.exit(1)
