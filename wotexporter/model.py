"""Un modèle WoT = .model + .visual_processed + .primitives_processed, ramené dans le repère de la pièce.

Repères
  BigWorld : X droite, Y haut, Z avant (main gauche)
  Blender  : X droite, Y avant, Z haut  ->  (x, z, y)
  WebGL    : X droite, Y haut, Z arrière ->  (x, y, -z)
Les maillages animés sont stockés dans le repère miroir de leurs os « BlendBone » :
on applique la matrice de repos pour obtenir la position réelle.
"""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

import numpy as np

from . import primitives as prim
from .bxml import floats, text
from .gamefiles import GameError, GameFiles


@dataclass
class Node:
    name: str
    parent: str | None
    world: np.ndarray  # 4x4, vecteurs lignes


@dataclass
class Mesh:
    name: str
    pos: np.ndarray
    normal: np.ndarray
    uv: np.ndarray
    tris: np.ndarray
    tri_mat: np.ndarray
    materials: list[dict]
    uv2: np.ndarray | None = None
    colour: np.ndarray | None = None
    bones: list[str] = field(default_factory=list)
    bone_idx: np.ndarray | None = None   # (n, 3)
    bone_w: np.ndarray | None = None     # (n, 3) somme = 1
    stream_names: list[str] = field(default_factory=list)


@dataclass
class Model:
    path: str
    model_xml: ET.Element
    visual_xml: ET.Element
    nodes: dict[str, Node]
    meshes: list[Mesh]


def material_from_xml(el: ET.Element) -> dict:
    props = []
    for p in el.findall("property"):
        if len(p):
            name = re.split(r"[\s>]", (p.text or "").strip())[0]
            value = p[0]
            if len(value):  # matrices : conservées telles quelles
                props.append([name, value.tag, [[c.tag, text(c)] for c in value]])
            else:
                props.append([name, value.tag, text(value)])
    extra = [[c.tag, text(c)] for c in el if c.tag not in ("identifier", "fx", "property") and len(c) == 0]
    return {"identifier": text(el, "identifier"), "fx": text(el, "fx"), "props": props, "extra": extra}


def material_to_xml(mat: dict) -> ET.Element:
    el = ET.Element("material")
    ET.SubElement(el, "identifier").text = mat["identifier"]
    if mat.get("fx"):
        ET.SubElement(el, "fx").text = mat["fx"]
    for tag, value in mat.get("extra", []):
        ET.SubElement(el, tag).text = value
    for name, kind, value in mat["props"]:
        p = ET.SubElement(el, "property")
        p.text = name
        v = ET.SubElement(p, kind)
        if isinstance(value, list):
            for tag, val in value:
                ET.SubElement(v, tag).text = val
        else:
            v.text = value
    return el


def textures(mat: dict) -> dict[str, str]:
    return {n: v for n, kind, v in mat["props"] if kind == "Texture" and isinstance(v, str) and v}


def read_nodes(visual: ET.Element) -> dict[str, Node]:
    out: dict[str, Node] = {}

    def rec(el, parent, world):
        m = np.eye(4)
        tr = el.find("transform")
        if tr is not None:
            for i in range(4):
                row = tr.find(f"row{i}")
                if row is not None:
                    m[i, :3] = floats(row.text)
        w = m @ world
        name = text(el, "identifier")
        out.setdefault(name, Node(name, parent, w))
        for c in el.findall("node"):
            rec(c, name, w)

    for n in visual.findall("node"):
        rec(n, None, np.eye(4))
    return out


def _weights(geo: prim.Geometry) -> tuple[np.ndarray, np.ndarray]:
    v = geo.vertices
    if "bone" in v.dtype.names:
        idx = np.zeros((len(v), 3), np.int32)
        idx[:, 0] = np.rint(v["bone"]).astype(np.int32) // 3
        w = np.zeros((len(v), 3), np.float32)
        w[:, 0] = 1
        return idx, w
    b = v["bones"].astype(np.int32)
    # L'ordre des octets est inversé : l'os principal est le 3e indice (poids octet 6),
    # le second le 2e indice (octet 5), le dernier reçoit le complément à 255.
    idx = b[:, [2, 1, 0]] // 3
    w0, w1 = b[:, 6], b[:, 5]
    w = np.stack([w0, w1, np.clip(255 - w0 - w1, 0, 255)], 1).astype(np.float32)
    return idx, w / np.maximum(w.sum(1, keepdims=True), 1)


def load(game: GameFiles, model_path: str) -> Model:
    model_xml = game.read_xml(model_path)
    base = text(model_xml, "nodefullVisual") or text(model_xml, "nodelessVisual") or re.sub(r"\.model$", "", model_path)
    vis_path = next((base + s for s in (".visual_processed", ".visual") if game.exists(base + s)), None)
    if not vis_path:
        raise GameError(f"Modèle incomplet dans les fichiers du jeu : {base}")
    visual = game.read_xml(vis_path)
    # Certains styles n'ont que leurs matériaux : la géométrie est empruntée au char de base.
    geo_base = text(visual, "primitivesName") or base
    prm_path = next((geo_base + s for s in (".primitives_processed", ".primitives") if game.exists(geo_base + s)), None)
    if not prm_path:
        raise GameError(f"Géométrie absente des fichiers du jeu : {geo_base}")
    if visual.find("node") is None:  # certains outils de mod oublient la hiérarchie
        root = ET.Element("node")
        ET.SubElement(root, "identifier").text = text(visual, "renderSet/node") or "Scene Root"
        tr = ET.SubElement(root, "transform")
        for i, row in enumerate(("1 0 0", "0 1 0", "0 0 1", "0 0 0")):
            ET.SubElement(tr, f"row{i}").text = row
        visual.insert(0, root)
    nodes = read_nodes(visual)
    data = prim.Primitives(game.read(prm_path))
    meshes = []
    for rs in visual.findall("renderSet"):
        for geom in rs.findall("geometry"):
            vname, iname = text(geom, "vertices"), text(geom, "primitive")
            streams = [text(s) for s in geom.findall("stream")]
            geo = data.geometry(vname, iname, streams)
            pos = geo.vertices["pos"].astype(np.float64)
            nrm = prim.unpack_normal(geo.vertices["normal"]).astype(np.float64)
            bi = bw = None
            bones = [text(n) for n in rs.findall("node")]
            # Sommets au format animé mais pièce déclarée fixe (vu dans des mods) : c'est une pièce fixe.
            rigid = not geo.skinned or len(bones) <= 1 and text(rs, "treatAsWorldSpaceObject") != "true"
            if not rigid:
                bi, bw = _weights(geo)
                bi = np.clip(bi, 0, max(len(bones) - 1, 0))
                mats = np.array([nodes[b].world if b in nodes else np.eye(4) for b in bones])
                blend = np.einsum("nk,nkij->nij", bw, mats[bi])
                pos = np.einsum("ni,nij->nj", np.c_[pos, np.ones(len(pos))], blend)[:, :3]
                nrm = np.einsum("ni,nij->nj", nrm, blend[:, :3, :3])
            else:
                bones = []
                node = nodes.get(text(rs, "node"))
                if node is not None:
                    pos = (np.c_[pos, np.ones(len(pos))] @ node.world)[:, :3]
                    nrm = nrm @ node.world[:3, :3]
            groups = geom.findall("primitiveGroup")
            mats, tris, tmat = [], [], []
            for i, g in enumerate(geo.groups):
                el = next((p for p in groups if text(p).isdigit() and int(text(p)) == i), None)
                m = el.find("material") if el is not None else None
                mats.append(material_from_xml(m) if m is not None else {"identifier": f"material_{i}", "fx": "", "props": [], "extra": []})
                t = geo.indices[g.start_index // 3:g.start_index // 3 + g.primitives]
                tris.append(t)
                tmat.append(np.full(len(t), i, np.int32))
            name = re.sub(r"\.?vertices$", "", vname) or re.sub(r".*/", "", base)
            meshes.append(Mesh(name, pos.astype(np.float32), nrm.astype(np.float32), geo.vertices["uv"].copy(),
                               np.concatenate(tris).astype(np.int32) if tris else np.zeros((0, 3), np.int32),
                               np.concatenate(tmat) if tmat else np.zeros(0, np.int32), mats,
                               geo.uv2, geo.colour, bones, bi, bw, streams))
    return Model(model_path, model_xml, visual, nodes, meshes)


def clone(el: ET.Element) -> ET.Element:
    return copy.deepcopy(el)
