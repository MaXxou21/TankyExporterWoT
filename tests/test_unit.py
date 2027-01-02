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


def _cube(at, size=0.2):
    v = np.array([[x, y, z] for x in (0, 1) for y in (0, 1) for z in (0, 1)], float) * size + at
    f = np.array([[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1], [2, 3, 7], [2, 7, 6], [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3]])
    return v, f


def _mesh(name, cubes):
    """cubes : [(position, matériau)]"""
    from wotexporter import model
    pos, tris, mat = [], [], []
    for i, (at, m) in enumerate(cubes):
        v, f = _cube(np.array(at, float))
        pos.append(v)
        tris.append(f + 8 * i)
        mat += [m] * len(f)
    pos = np.concatenate(pos)
    mats = [{"identifier": f"m{i}", "fx": "", "props": [["diffuseMap", "Texture", f"vehicles/x/Tank{i}_hull_AM.dds"]]} for i in range(3)]
    return model.Mesh(name=name, pos=pos, normal=pos * 0, uv=pos[:, :2], tris=np.concatenate(tris).astype(np.int32), tri_mat=np.array(mat, np.int32),
                      materials=mats, uv2=None, colour=None, bones=[], bone_idx=None, bone_w=None)


def test_split_pieces():
    from wotexporter import split
    original = _mesh("Hull", [((0, 0, 0), 0), ((1, 0, 0), 0)])
    # base intacte + deux pièces éloignées du même matériau (la 2e en deux blocs qui se touchent) + un autre matériau
    mod = _mesh("Hull", [((0, 0, 0), 0), ((1, 0, 0), 0), ((3, 0, 0), 1), ((3.2, 0, 0), 1), ((5, 0, 0), 1), ((5.21, 0, 0), 1), ((3, 1, 0), 2)])
    out = split.split("Hull", [mod], [original])
    assert [(m.name, added, origin, len(m.tris)) for m, added, origin in out] == [
        ("Hull", False, "Hull", 24), ("Hull_Tank1_hull_01", True, "Hull", 24), ("Hull_Tank1_hull_02", True, "Hull", 24), ("Hull_Tank2_hull_01", True, "Hull", 12)]
    same = split.split("Hull", [original], [original])
    assert len(same) == 1 and not same[0][1] and len(same[0][0].tris) == 24


def test_regroup():
    from wotexporter import importer
    arr = {}
    for k, n in (("m0", 3), ("m1", 4), ("m2", 3)):
        arr |= {k + "_pos": np.zeros((n, 3)), k + "_loopv": np.array([[0, 1, 2]]), k + "_nrm": np.zeros((1, 3, 3)), k + "_uv": np.zeros((1, 3, 2)), k + "_mat": np.array([0])}
    md = {"skinned": False, "flip": False, "groups": []}
    out = importer.regroup([{**md, "key": "m0", "name": "a", "origin": "Hull", "materials": ["x"]}, {**md, "key": "m1", "name": "b", "origin": "Hull", "materials": ["y"]},
                            {**md, "key": "m2", "name": "c", "origin": "", "materials": ["x"]}], arr)
    assert [m["name"] for m in out] == ["Hull", "c"] and out[0]["materials"] == ["x", "y"]
    k = out[0]["key"]
    assert arr[k + "_loopv"].tolist() == [[0, 1, 2], [3, 4, 5]] and arr[k + "_mat"].tolist() == [0, 1] and len(arr[k + "_pos"]) == 7


def test_split_game():
    from wotexporter import split
    # corps, caisse à outils posée dessus avec un petit loquet, et un élément éloigné
    mesh = _mesh("Hull", [((0, 0, 0), 0), ((2, 0, 0), 0), ((2.05, 0.3, 0.05), 0), ((5, 0, 0), 0)])
    v = mesh.pos
    v[:8] = v[:8] * 5                       # corps : 1 m
    v[16:24] = (v[16:24] - v[16]) * 0.2 + [2.05, 0.2, 0.05]  # loquet : 4 cm, collé à la caisse
    out = split.split_game("Hull", [mesh])
    assert [(m.name, added, len(m.tris)) for m, added, _ in out] == [("Hull_Tank0_hull_01", True, 24), ("Hull", False, 12), ("Hull_Tank0_hull_02", True, 12)] or \
        sorted(len(m.tris) for m, _, _ in out) == [12, 12, 24]
    assert sum(not added for _, added, _ in out) == 1 and {o for _, _, o in out} == {"Hull"}


def test_regroup_bones():
    from wotexporter import importer
    arr = {}
    for k, bi in (("m0", [0, 0, -1]), ("m1", [0, 1, 1])):
        arr |= {k + "_pos": np.zeros((3, 3)), k + "_loopv": np.array([[0, 1, 2]]), k + "_nrm": np.zeros((1, 3, 3)), k + "_uv": np.zeros((1, 3, 2)),
                k + "_mat": np.array([0]), k + "_bi": np.array(bi)[:, None], k + "_bw": np.ones((3, 1))}
    md = {"skinned": True, "flip": False, "origin": "roue", "materials": ["x"], "name": "a"}
    out = importer.regroup([{**md, "key": "m0", "groups": ["A"]}, {**md, "key": "m1", "groups": ["B", "A"]}], arr)
    assert len(out) == 1 and out[0]["groups"] == ["A", "B"] and arr[out[0]["key"] + "_bi"].ravel().tolist() == [0, 0, -1, 1, 0, 0]


def test_folder_of_wotmods(tmp_path):
    from wotexporter import mods
    sub = tmp_path / "skins" / "été"
    sub.mkdir(parents=True)
    install.write_wotmod(tmp_path / "skins" / "a.wotmod", {"vehicles/x/T/a.model": b"1"}, "a")
    install.write_wotmod(sub / "b.WOTMOD", {"vehicles/x/T/b.model": b"2"}, "b")
    (sub / "notes.txt").write_text("rien")
    out = mods.find_sources(None, [str(tmp_path / "skins")], "added")
    assert [(Path(s["path"]).name, s["added"]) for s in out] == [("skins", True), ("a.wotmod", False), ("b.WOTMOD", False)] and out[0]["archives"] == 2
    m = mods.ModFiles(SimpleNamespace(), out[2]["path"])
    assert m.read("vehicles/x/T/b.model") == b"2"
    (sub / "b.WOTMOD").unlink()  # l'archive ne doit pas rester verrouillée


def test_delete_wgpdc(tmp_path):
    f = tmp_path / "data.wgpdc"
    f.write_bytes(b"x")
    (tmp_path / "autre.wgpdc").write_bytes(b"x")
    assert install.delete_wgpdc(tmp_path) == "deleted" and not f.exists() and (tmp_path / "autre.wgpdc").exists()
    assert install.delete_wgpdc(tmp_path) == "absent"
    f.write_bytes(b"x")
    with f.open("rb"):  # jeu ouvert
        assert install.delete_wgpdc(tmp_path) == "locked"


def test_install_keeps_wgpdc_when_disabled(tmp_path, monkeypatch):
    from wotexporter import server
    monkeypatch.setattr(server, "DATA_DIR", tmp_path / "data")
    game = fake_game(tmp_path)
    game.root = tmp_path
    f = tmp_path / "data.wgpdc"
    f.write_bytes(b"x")
    app = server.App()
    app.game, app.catalog = game, object()
    app.built = {"project": "p", "tank": "T", "files": {"scripts/x.xml": b"1", "vehicles/british/A/b.dds": b"3", "vehicles/russian/T/normal/a.model": b"2"}}
    r = app.api_install({"wgpdc": False})
    assert r["wgpdc"] == "kept" and f.exists() and Path(r["folder"]) == game.res_mods / "vehicles" / "russian" / "T"
    assert app.api_install({"wgpdc": True})["wgpdc"] == "deleted" and not f.exists()


def _png64(w, h, fmt="PNG"):
    import base64
    import io
    b = io.BytesIO()
    Image.new("RGB", (w, h)).save(b, fmt)
    return base64.b64encode(b.getvalue()).decode()


def test_icon_paths_and_install(tmp_path, monkeypatch):
    import zipfile

    from wotexporter import icons, server
    monkeypatch.setattr(server, "DATA_DIR", tmp_path / "data")
    game = fake_game(tmp_path)
    game.packages = tmp_path / "pk"
    game.packages.mkdir()
    with zipfile.ZipFile(game.packages / "gui-part1.pkg", "w") as z:
        z.writestr("gui/maps/icons/vehicle/small/ussr-R45_IS-7.PNG", b"")
    tank = {"nation": "ussr", "tag": "R45_IS-7", "name": "IS-7"}
    rel = icons.paths(tank, icons.game_names(game))
    assert rel["420x307"].endswith("/420x307/r45_is_7.png") and rel["380x304"].endswith("/x380x304/r45_is_7.png")
    assert rel["160x100"] == "gui/maps/icons/vehicle/ussr-R45_IS-7.png" and rel["124x31"].endswith("/small/ussr-R45_IS-7.PNG")
    app = server.App()
    app.game, app.catalog = game, SimpleNamespace(tanks={"ussr:R45_IS-7": tank})
    images = {s: _png64(*map(int, s.split("x"))) for s in icons.SIZES}
    with pytest.raises(gamefiles.GameError):  # mauvaise taille : rien n'est installé
        app.api_icon({"tank_id": "ussr:R45_IS-7", "images": {**images, "120x96": _png64(10, 10)}})
    with pytest.raises(gamefiles.GameError):
        icons.png(_png64(8, 8, "JPEG"))
    assert not app.installs.items
    old = game.res_mods / rel["420x307"]
    old.parent.mkdir(parents=True)
    old.write_bytes(b"ancienne")
    r = app.api_icon({"tank_id": "ussr:R45_IS-7", "images": images})
    assert r["backups"] == 1 and all((game.res_mods / p).is_file() for p in rel.values())
    with Image.open(game.res_mods / rel["160x100"]) as im:
        assert im.size == (160, 100) and im.format == "PNG"
    app.api_uninstall({"id": r["id"]})
    assert old.read_bytes() == b"ancienne" and not (game.res_mods / rel["160x100"]).exists()


def test_capture_theme_background(tmp_path, monkeypatch):
    from wotexporter import server
    monkeypatch.setattr(server, "DATA_DIR", tmp_path / "data")
    app = server.App()
    app.cfg["workspace"] = str(tmp_path / "ws")
    a, b = (app.api_capture({"name": "a/../b", "image": _png64(30, 20)})["path"] for _ in range(2))
    assert a != b and Path(a).parent == tmp_path / "ws" / "captures"
    good = {"bg": "#000000", "panel": "#111111", "text": "#FFFFFF", "accent": "#d9b44a", "opacity": 400}
    app.api_ui({"theme": good, "light": {"preset": "karelia", "az": 400, "el": -5, "power": 999}})
    ui = server.App().state()["ui"]
    assert ui["theme"]["opacity"] == 100 and ui["light"] == {"preset": "karelia", "az": 40, "el": 0, "power": 300} and not ui["background"]
    with pytest.raises(gamefiles.GameError):
        app.api_ui({"theme": {**good, "bg": "red;}"}})
    src = tmp_path / "grand.png"
    Image.new("RGBA", (4000, 1000), (9, 9, 9, 99)).save(src)
    app.api_background({"path": str(src)})
    with Image.open(app.background) as im:
        assert im.size == (2560, 640)
    (tmp_path / "faux.png").write_text("non")
    with pytest.raises(gamefiles.GameError):
        app.api_background({"path": str(tmp_path / "faux.png")})
    app.api_background({"remove": True})
    assert src.exists() and not app.background.exists()
