import struct
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wotexporter import bxml, exporter, gamefiles, importer, install, primitives, textures  # noqa: E402


def test_bxml_binary():
    # racine <root> : a="salut", b=(entier 7), c=(1.0 2.0)
    names = b"".join(n + b"\0" for n in (b"a", b"b", b"c")) + b"\0"
    data = b"salut" + b"\x07" + struct.pack("<2f", 1, 2)
    body = struct.pack("<HI", 3, 0)
    for i, (kind, end) in enumerate([(1, 5), (2, 6), (3, 14)]):
        body += struct.pack("<HI", i, kind << 28 | end)
    root = bxml.parse(struct.pack("<IB", bxml.MAGIC, 0) + names + body + data)
    assert [(c.tag, c.text) for c in root] == [("a", "salut"), ("b", "7"), ("c", "1.000000 2.000000")]
    again = bxml.parse(bxml.dumps(root).encode())
    assert [(c.tag, c.text) for c in again] == [(c.tag, c.text) for c in root]


def test_normals_pack_roundtrip():
    v = np.random.default_rng(1).normal(size=(2000, 3))
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    assert np.abs(primitives.unpack_normal(primitives.pack_normal(v)) - v).max() < 0.02


def test_weights_bytes_sum_and_order():
    idx, w = np.array([[4, 9, 2], [1, 0, 0]]), np.array([[0.2, 0.7, 0.1], [1.0, 0, 0]])
    b = importer.quantize(idx, w)
    assert b[0, 2] == 27 and b[0, 1] == 12 and b[0, 0] == 6  # os principal en 3e octet
    assert abs(int(b[0, 6]) - 178) <= 1 and abs(int(b[0, 5]) - 51) <= 1
    assert b[1].tolist() == [3, 3, 3, 0, 0, 0, 255, 0]


@pytest.mark.parametrize("size,fmt", [((64, 32), "DXT1"), ((100, 60), "DXT5"), ((16, 16), None)])
def test_dds(size, fmt):
    im = Image.linear_gradient("L").resize(size).convert("RGBA")
    data = textures.encode_dds(im, fmt)
    out = textures.decode(data)
    assert all(s & (s - 1) == 0 for s in out.size)
    w, h = out.size
    block = 8 if data[84:88] == b"DXT1" else 16
    want, n = 128, 0
    while True:
        want += max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * block
        n += 1
        if w == h == 1:
            break
        w, h = max(1, w // 2), max(1, h // 2)
    assert len(data) == want and struct.unpack_from("<I", data, 28)[0] == n
    ref = np.asarray(im.resize(out.size).convert("L"), int)
    assert np.abs(np.asarray(out.convert("L"), int) - ref).mean() < 6


def test_safe_name():
    assert exporter.safe_name("Caisse à outils (n°1)") == "Caisse_a_outils_n1"
    assert exporter.safe_name("箱") == "objet"


def fake_game(tmp_path):
    root = tmp_path / "res_mods" / "1.0"
    root.mkdir(parents=True)
    return SimpleNamespace(res_mods=root, mod_path=lambda rel: gamefiles.GameFiles.mod_path(SimpleNamespace(res_mods=root), rel))


def test_install_backup_uninstall(tmp_path):
    game = fake_game(tmp_path)
    mine = game.res_mods / "vehicles/a.model"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"ancien")
    inst = install.Installs(tmp_path / "data")
    inst.install(game, "projet", {"vehicles/a.model": b"v1", "vehicles/b/c.dds": b"tex"})
    r = inst.install(game, "projet", {"vehicles/a.model": b"v2"})  # mise à jour : c.dds devient périmé
    assert mine.read_bytes() == b"v2" and not (game.res_mods / "vehicles/b").exists()
    assert len(install.Installs(tmp_path / "data").items) == 1
    inst.uninstall(r["id"])
    assert mine.read_bytes() == b"ancien"


def test_uninstall_keeps_user_changes(tmp_path):
    game = fake_game(tmp_path)
    inst = install.Installs(tmp_path / "data")
    r = inst.install(game, "p", {"x/y.model": b"app"})
    (game.res_mods / "x/y.model").write_bytes(b"retouche")
    assert inst.uninstall(r["id"])["kept"] == ["x/y.model"]
    assert (game.res_mods / "x/y.model").read_bytes() == b"retouche"


def test_no_escape_from_res_mods(tmp_path):
    with pytest.raises(gamefiles.GameError):
        fake_game(tmp_path).mod_path("../../evil.txt")


def test_wotmod_is_stored(tmp_path):
    p = tmp_path / "m.wotmod"
    install.write_wotmod(p, {"vehicles/a.model": b"x" * 100}, "Mon & mod")
    with zipfile.ZipFile(p) as z:
        assert all(i.compress_type == zipfile.ZIP_STORED for i in z.infolist())
        assert {"meta.xml", "res/", "res/vehicles/", "res/vehicles/a.model"} == set(z.namelist())
        bxml.parse(z.read("meta.xml"))

def test_mod_overlay(tmp_path):
    from wotexporter import mods
    game = {"vehicles/a/t/x.dds": b"jeu", "vehicles/a/t/x_hd.dds": b"jeu hd", "vehicles/a/t/y.dds": b"y", "vehicles/a/t/y_hd.dds": b"y hd"}
    base = SimpleNamespace(exists=lambda p: p.lower() in game, read=lambda p: game[p.lower()], real_name=lambda p: p, version="1")
    d = tmp_path / "res_mods" / "1.0" / "vehicles" / "a" / "T"
    d.mkdir(parents=True)
    (d / "X.dds").write_bytes(b"mod")
    (d / "y.dds").write_bytes(b"y")
    (tmp_path / "res_mods" / "1.0" / "readme.txt").write_bytes(b"")
    with zipfile.ZipFile(tmp_path / "m.wotmod", "w") as z:
        z.write(d / "X.dds", "res/vehicles/a/T/X.dds")
        z.write(d / "y.dds", "res/vehicles/a/T/y.dds")
    for src in (tmp_path / "res_mods" / "1.0", tmp_path, tmp_path / "m.wotmod"):
        m = mods.ModFiles(base, src)
        assert sorted(m.entries) == ["vehicles/a/t/x.dds", "vehicles/a/t/y.dds"] and m.version == "1"
        assert m.read("vehicles/a/t/x.dds") == b"mod" and m.read("vehicles/a/t/y_hd.dds") == b"y hd" or not m.exists("vehicles/a/t/y_hd.dds")
        assert not m.exists("vehicles/a/t/x_hd.dds")  # la HD d'origine masquerait la modification
        assert m.changed("vehicles/a/T/X.dds") and not m.changed("vehicles/a/t/y.dds")
        m.close()


def test_darkened():
    im = Image.linear_gradient("L").resize((64, 64)).convert("RGB")
    dark = im.point(lambda v: round(255 * (v / 255 / 12.92 if v <= 10 else ((v / 255 + 0.055) / 1.055) ** 2.4)))
    a, b = textures.encode_dds(im, "DXT1"), textures.encode_dds(dark, "DXT1")
    assert textures.darkened(b, a) and not textures.darkened(a, a)
    assert not textures.darkened(textures.encode_dds(im.point(lambda v: 255 - v), "DXT1"), a)


def test_workspace_change(tmp_path, monkeypatch):
    import time
    from wotexporter import server
    monkeypatch.setattr(server, "DATA_DIR", tmp_path / "data")
    a, b = tmp_path / "ancien", tmp_path / "disque é" / "nouveau"
    for n in ("char1", "char2"):
        (a / n / "textures").mkdir(parents=True)
        (a / n / "project.json").write_text(n)
        (a / n / "textures" / "t.png").write_bytes(b"x")
    app = server.App()
    app.api_settings({"workspace": str(a)})
    r = app.api_settings({"workspace": str(b)})
    assert app.workspace == b and b.is_dir() and r["oldProjects"] == 2
    (b / "char2").mkdir()
    (b / "char2" / "project.json").write_text("récent")
    app.api_copy_projects({"from": str(a)})
    while app.job["running"]:
        time.sleep(0.02)
    assert app.job["result"] == {"copied": 1, "kept": ["char2"]}
    assert (b / "char1" / "textures" / "t.png").read_bytes() == b"x" and (b / "char2" / "project.json").read_text() == "récent"
    assert (a / "char1" / "project.json").exists()
    assert server.App().workspace == b  # conservé au redémarrage
    for bad in ("relatif", str(a / "char1" / "project.json")):
        with pytest.raises(gamefiles.GameError):
            app.api_settings({"workspace": bad})
    assert app.workspace == b
