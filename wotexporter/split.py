"""Décortique un char déjà modifié : sépare la base du char et chaque pièce ajoutée."""
from __future__ import annotations

import os
import re
from dataclasses import replace

import numpy as np

from .model import Mesh, textures

GAP = 0.02      # deux éléments de même matériau à moins de 2 cm forment une seule pièce
SMALL = 24      # sous ce nombre de triangles, un élément isolé rejoint la pièce voisine…
REACH = 0.25    # … si elle est à moins de 25 cm
MAX_PIECES = 60  # par matériau


def _union(n: int, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Étiquette de composante pour n éléments reliés par les paires (a, b)."""
    lab = np.arange(n)
    while len(a):
        m = np.minimum(lab[a], lab[b])
        new = lab.copy()
        np.minimum.at(new, lab[a], m)
        np.minimum.at(new, lab[b], m)
        new = new[new]
        if (new == lab).all():
            break
        lab = new
    return np.unique(lab, return_inverse=True)[1].reshape(-1)


def components(pos: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """Numéro d'élément connexe de chaque triangle (sommets superposés recollés)."""
    _, inv = np.unique(np.round(pos * 1e4).astype(np.int64), axis=0, return_inverse=True)
    t = inv.reshape(-1)[tris]
    lab = _union(int(t.max()) + 1, np.r_[t[:, 0], t[:, 1]], np.r_[t[:, 1], t[:, 2]])
    return np.unique(lab[t[:, 0]], return_inverse=True)[1].reshape(-1)


def _samples(p: np.ndarray, owner: np.ndarray, step: float) -> tuple[np.ndarray, np.ndarray]:
    """Points répartis sur les triangles : deux tôles se touchent même sans sommet commun."""
    edge = np.linalg.norm(p - p[:, [1, 2, 0]], axis=2).max(1)
    n = np.clip(np.ceil(edge / step), 1, 60).astype(int)
    pts, own = [], []
    for k in np.unique(n):
        i, j = np.meshgrid(np.arange(k + 1), np.arange(k + 1), indexing="ij")
        ok = i + j <= k
        w = np.stack([i[ok], j[ok], k - i[ok] - j[ok]], 1) / k
        sel = n == k
        pts.append(np.einsum("wc,tcx->twx", w, p[sel]).reshape(-1, 3))
        own.append(np.repeat(owner[sel], len(w)))
    return np.concatenate(pts), np.concatenate(own)


def _touching(pts: np.ndarray, own: np.ndarray, n: int, size: float) -> np.ndarray:
    """Relie les éléments qui partagent une même case ou deux cases voisines."""
    cells = np.floor(pts / size).astype(np.int64)
    a_all, b_all = [], []
    base = cells.min(0) - 1
    span = cells.max(0) - base + 2

    def code(c):
        c = c - base
        return (c[:, 0] * span[1] + c[:, 1]) * span[2] + c[:, 2]
    packed, at = np.unique(code(cells) * n + own, return_index=True)
    key, owners, cells = packed // n, packed % n, cells[at]
    same = key[1:] == key[:-1]
    a_all.append(owners[:-1][same])
    b_all.append(owners[1:][same])
    first_key, first = np.unique(key, return_index=True)
    for d in np.ndindex(3, 3, 3):
        if d <= (1, 1, 1):
            continue
        k2 = code(cells + np.array(d) - 1)
        at = np.clip(np.searchsorted(first_key, k2), 0, len(first_key) - 1)
        hit = first_key[at] == k2
        a_all.append(owners[hit])
        b_all.append(owners[first[at[hit]]])
    return _union(n, np.concatenate(a_all), np.concatenate(b_all))


def pieces(pos: np.ndarray, tris: np.ndarray, comp: np.ndarray) -> np.ndarray:
    """Regroupe les éléments connexes en pièces : ceux qui se touchent vont ensemble."""
    comp = np.unique(comp, return_inverse=True)[1].reshape(-1)
    n = int(comp.max()) + 1
    if n == 1:
        return comp
    p = pos[tris].astype(float)
    pts, own = _samples(p, comp, GAP)
    lab = _touching(pts, own, n, GAP)[comp]
    # Les miettes (vis, feuilles isolées…) rejoignent la pièce la plus proche.
    count = np.bincount(lab)
    small = count < SMALL
    if len(count) - int(small.sum()) > MAX_PIECES:
        small = count < np.sort(count)[-MAX_PIECES]
    if small.any() and not small.all():
        corners, owner = p.reshape(-1, 3), np.repeat(lab, 3)
        big = ~small[owner]
        bp, bo = corners[big], owner[big]
        for i in np.nonzero(small)[0]:
            c = corners[owner == i].mean(0)
            d = np.linalg.norm(bp - c, axis=1)
            j = int(d.argmin())
            if d[j] < REACH or len(count) > MAX_PIECES:
                lab[lab == i] = bo[j]
                small[i] = False
    # Celles qui restent (rangée de boulons, tuiles…) se regroupent entre voisines.
    left = np.nonzero(small[lab])[0]
    if len(left):
        ids, own = np.unique(lab[left], return_inverse=True)
        if len(ids) > 1:
            near = _touching(p[left].reshape(-1, 3), np.repeat(own.reshape(-1), 3), len(ids), REACH)
            lab[left] = len(count) + near[own.reshape(-1)]
    return np.unique(lab, return_inverse=True)[1].reshape(-1)


def _original(mesh: Mesh, comp: np.ndarray, originals: list[Mesh]) -> np.ndarray:
    """Triangles appartenant à un élément inchangé du modèle du jeu."""
    if not originals:
        return np.zeros(len(mesh.tris), bool)
    ref = np.concatenate([m.pos for m in originals]).astype(float)
    pos = mesh.pos.astype(float)

    def codes(p, shift):  # deux grilles décalées : l'arrondi ne peut pas séparer deux points confondus dans les deux
        q = np.floor(p / 0.002 + shift).astype(np.int64) + 50_000
        return (q[:, 0] * 100_003 + q[:, 1]) * 100_003 + q[:, 2]
    known = np.zeros(len(pos), bool)
    for s in (np.zeros(3), np.full(3, 0.5), np.array([0.5, 0, 0]), np.array([0, 0.5, 0]), np.array([0, 0, 0.5])):
        known |= np.isin(codes(pos, s), codes(ref, s))
    share = np.bincount(comp, known[mesh.tris].mean(1)) / np.bincount(comp)
    return share[comp] > 0.8


def subset(mesh: Mesh, sel: np.ndarray, name: str) -> Mesh:
    tris = mesh.tris[sel]
    used, inv = np.unique(tris, return_inverse=True)
    mats, tmat = np.unique(mesh.tri_mat[sel], return_inverse=True)

    def take(a):
        return a[used] if a is not None and len(a) == len(mesh.pos) else None
    return replace(mesh, name=name, pos=mesh.pos[used], normal=mesh.normal[used], uv=mesh.uv[used], tris=inv.reshape(-1, 3).astype(np.int32),
                   tri_mat=tmat.reshape(-1).astype(np.int32), materials=[mesh.materials[i] for i in mats], uv2=take(mesh.uv2), colour=take(mesh.colour),
                   bone_idx=take(mesh.bone_idx), bone_w=take(mesh.bone_w))


def label(mesh: Mesh) -> str:
    """Nom parlant : celui de la texture principale, donc du char d'où vient la pièce."""
    if not len(mesh.tris):
        return "vide"
    main = mesh.materials[int(np.bincount(mesh.tri_mat).argmax())]
    stem = os.path.basename(textures(main).get("diffuseMap", "")).rsplit(".", 1)[0]
    return (re.sub(r"_AM$", "", stem, flags=re.I) or main["identifier"])[:44]


def split(part: str, meshes: list[Mesh], originals: list[Mesh]) -> list[tuple[Mesh, bool, str]]:
    """[(maillage, ajouté, maillage de départ)] : la base du char garde son nom, chaque ajout reçoit celui de sa texture."""
    names = {m.name for m in originals}
    out: list[tuple[Mesh, bool, str]] = []
    for mesh in meshes:
        if not len(mesh.tris):
            continue
        if names and mesh.name not in names:  # déjà séparé par l'auteur du mod : on respecte son découpage
            out.append((replace(mesh, name=f"{part}_{label(mesh)}"), True, mesh.name))
            continue
        comp = components(mesh.pos, mesh.tris)
        base = _original(mesh, comp, originals)
        if base.any():
            out.append((subset(mesh, base, mesh.name), False, mesh.name))
        for i in np.unique(mesh.tri_mat[~base]):
            sel = np.nonzero(~base & (mesh.tri_mat == i))[0]
            lab = np.zeros(len(sel), int) if part == "Chassis" else pieces(mesh.pos, mesh.tris[sel], comp[sel])
            for k in np.argsort(-np.bincount(lab), kind="stable"):
                m = subset(mesh, sel[lab == k], "")
                m.name = f"{part}_{label(m)}"
                out.append((m, True, mesh.name))
    count: dict[str, int] = {}
    for m, added, _ in out:
        if added:
            count[m.name] = count.get(m.name, 0) + 1
            m.name = f"{m.name}_{count[m.name]:02d}"
    return out
