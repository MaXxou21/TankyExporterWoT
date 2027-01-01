"""Aller-retour réel jeu -> Blender -> jeu. Nécessite WoT et Blender ; ignoré sinon.

WOT_PATH : dossier du jeu. WOT_TANKS : « id|style|état » séparés par des virgules.
Rien n'est écrit dans le dossier du jeu.
"""
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wotexporter import blender, bxml, exporter, importer, model, primitives  # noqa: E402
from wotexporter.catalog import Catalog  # noqa: E402
from wotexporter.gamefiles import GameFiles  # noqa: E402

GAME = os.environ.get("WOT_PATH", r"C:\Games\World_of_Tanks_EU")
CASES = os.environ.get("WOT_TANKS", "ussr:R97_Object_140|default|undamaged").split(",")
FORMATS = os.environ.get("WOT_FORMATS", "blend,fbx,glb").split(",")
pytestmark = pytest.mark.skipif(not Path(GAME, "res", "packages").is_dir() or not blender.find(), reason="jeu ou Blender absent")


class Overlay:
    """Fichiers du jeu recouverts par les fichiers produits."""
    def __init__(self, game, files):
        self.g, self.f = game, {k.lower(): v for k, v in files.items()}

    def exists(self, p):
        return p.lower() in self.f or self.g.exists(p)

    def read(self, p):
        return self.f.get(p.lower()) or self.g.read(p)

    def read_xml(self, p):
        return bxml.parse(self.read(p))


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    cache = Path(os.environ.get("WOT_CACHE") or tmp_path_factory.mktemp("cache"))
    game = GameFiles(GAME, cache)
    return game, Catalog(game), exporter.MaterialDB(tmp_path_factory.mktemp("db") / "m.json"), tmp_path_factory.mktemp("ws")


def soup(m):
    """Tous les coins de triangles d'une pièce : position, normale, uv, poids par os."""
    pos, nrm, uv, tri_n, weights, n = [], [], [], 0, [], 0
    for x in m.meshes:
        f = x.tris.reshape(-1)
        pos.append(x.pos[f]), nrm.append(x.normal[f]), uv.append(x.uv[f])
        tri_n += len(x.tris)
        if x.bones:
            ids = np.array([sorted(all_bones(m)).index(b) for b in x.bones])
            centre = (ids[x.bone_idx[f]] * x.bone_w[f]).sum(1)
        else:
            centre = np.zeros(len(f))
        weights.append(centre)
    return np.concatenate(pos), np.concatenate(nrm), np.concatenate(uv), np.concatenate(weights), tri_n


def all_bones(m):
    return {b for x in m.meshes for b in x.bones}


def compare(orig, new, name):
    a, b = soup(orig), soup(new)
    assert abs(a[4] - b[4]) <= max(2, a[4] * 0.002), f"{name}: triangles {a[4]} -> {b[4]}"

    def rows(s):
        k = np.c_[np.round(s[0] * 2000), np.round(s[2] * 2000)].astype(np.int64)
        return k
    # chaque coin d'origine doit exister à l'arrivée, à l'arrondi près
    table = {}
    for i, r in enumerate(map(tuple, rows(b))):
        table.setdefault(r, []).append(i)
    hit = err_n = err_w = 0
    idx = np.random.default_rng(0).choice(len(a[0]), min(4000, len(a[0])), replace=False)
    ra = rows(a)
    for i in idx:
        found = []
        for d in np.ndindex(2, 2, 2):
            key = np.array(ra[i])
            base = np.floor(a[0][i] * 2000).astype(np.int64)
            key[:3] = base + d
            found += table.get(tuple(key), [])
        found += table.get(tuple(ra[i]), [])
        if not found:
            continue
        hit += 1
        err_n += (b[1][found] @ a[1][i]).max() < 0.97
        err_w += np.abs(b[3][found] - a[3][i]).min() > 0.15
    ratio = hit / len(idx)
    print(f"   {name}: {a[4]} triangles, coins retrouvés {ratio:.1%}, normales fausses {err_n / max(hit, 1):.1%}, poids faux {err_w / max(hit, 1):.1%}")
    assert ratio > 0.93 and err_n / hit < 0.02 and err_w / hit < 0.01, name


@pytest.mark.parametrize("case", CASES)
def test_roundtrip(env, case):
    game, cat, db, ws = env
    tank, skin, state = case.split("|")
    sel = {"tank_id": tank, "skin": skin, "state": state, "segments": True}
    out = exporter.export(game, cat, db, blender.find(), ws, sel, FORMATS, hd=False)
    print("\n", case, out["warnings"])
    parts = cat.resolve(**sel)
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(lambda f: importer.convert(game, cat, db, blender.find(), Path(out["files"][f]), {}), FORMATS))
    for fmt, res in zip(FORMATS, results):
        print(fmt, "avertissements:", res["warnings"], "corrections:", res["fixes"])
        assert not any(k.endswith(".dds") for k in res["files"]), "aucune texture n'a changé"
        over = Overlay(game, res["files"])
        for p in parts:
            orig, new = model.load(game, p["model"]), model.load(over, p["model"])
            assert new.visual_xml.find("geometrySize") is not None
            compare(orig, new, f"{fmt}/{p['part']}")
            fx = lambda m: sorted({(t["identifier"], t["fx"], tuple(sorted(model.textures(t).items()))) for x in m.meshes for t in x.materials})  # noqa: E731
            assert fx(orig) == fx(new), f"{fmt}/{p['part']}: matériaux"
            for n, node in orig.nodes.items():
                assert np.allclose(node.world, new.nodes[n].world, atol=2e-3), f"{fmt}/{p['part']}: nœud {n}"


def test_primitives_rewrite(env):
    """Relire puis réécrire la géométrie d'origine doit la restituer octet pour octet."""
    game, cat, *_ = env
    for p in cat.resolve("ussr:R97_Object_140"):
        m = model.load(game, p["model"])
        base = p["model"][:-6]
        data = primitives.Primitives(game.read(base + ".primitives_processed"))
        w = primitives.Writer()
        for rs in m.visual_xml.findall("renderSet/geometry"):
            name = bxml.text(rs, "vertices")
            w.add(name.replace(".vertices", ""), data.geometry(name, bxml.text(rs, "primitive"), [bxml.text(s) for s in rs.findall("stream")]))
        again = primitives.Primitives(w.tobytes())
        for name, body in w.parts:
            pos, size = data.sections.get(name) or data.sections[name.rsplit(".", 1)[1]]
            # Le jeu laisse des octets quelconques après les noms de format (64 octets) : ils ne comptent pas.
            skip = 64 if name.endswith("indices") else 132
            assert data.data[pos:pos + size][skip:len(body)] == body[skip:], name
            pos, size = again.sections[name]
            assert again.data[pos:pos + size] == body


def test_tangents_match_game(env):
    game, cat, *_ = env
    for p in cat.resolve("ussr:R97_Object_140"):
        m = model.load(game, p["model"])
        data = primitives.Primitives(game.read(p["model"][:-6] + ".primitives_processed"))
        for g in m.visual_xml.findall("renderSet/geometry"):
            geo = data.geometry(bxml.text(g, "vertices"), bxml.text(g, "primitive"))
            v = geo.vertices
            n = primitives.unpack_normal(v["normal"]).astype(float)
            t, b = importer.tangents(v["pos"].astype(float), n, v["uv"].astype(float), geo.indices.astype(int))
            for mine, ref in ((t, v["tangent"]), (b, v["binormal"])):
                dot = (mine * primitives.unpack_normal(ref)).sum(1)
                assert np.median(dot) > 0.97, p["part"]
                assert (dot > 0.5).mean() > 0.95, p["part"]
