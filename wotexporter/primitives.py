"""Lecture / écriture des fichiers .primitives_processed (géométrie)."""
from __future__ import annotations

import struct
from dataclasses import dataclass, field

import numpy as np

MAGIC = 0x42A14E65

_BASE = [("pos", "<3f4"), ("normal", "4u1"), ("uv", "<2f4")]
_TB = [("tangent", "4u1"), ("binormal", "4u1")]
FORMATS: dict[str, np.dtype] = {
    "set3/xyznuvtbpc": np.dtype(_BASE + _TB),
    "set3/xyznuviiiwwtbpc": np.dtype(_BASE + [("bones", "8u1")] + _TB),
    "set3/xyznuvitbpc": np.dtype(_BASE + [("bone", "<f4")] + _TB),
    "set3/xyznuvpc": np.dtype(_BASE),
}
RIGID = ("BPVTxyznuvtb", "set3/xyznuvtbpc")
SKINNED = ("BPVTxyznuviiiwwtb", "set3/xyznuviiiwwtbpc")


@dataclass
class Group:
    start_index: int
    primitives: int
    start_vertex: int
    vertices: int


@dataclass
class Geometry:
    """Une paire vertices/indices, telle que stockée (repère BigWorld, enroulement BigWorld)."""
    vertices: np.ndarray
    indices: np.ndarray  # (n, 3)
    groups: list[Group]
    uv2: np.ndarray | None = None
    colour: np.ndarray | None = None

    @property
    def skinned(self) -> bool:
        return "bones" in self.vertices.dtype.names or "bone" in self.vertices.dtype.names


def unpack_normal(raw: np.ndarray) -> np.ndarray:
    b = raw[:, :3].astype(np.float32)
    v = np.where(b < 128, b - 127, b - 128) / 127.0
    n = np.linalg.norm(v, axis=1, keepdims=True)
    return v / np.where(n < 1e-6, 1, n)


def pack_normal(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v, axis=1, keepdims=True)
    q = np.rint(np.clip(v / np.where(n < 1e-9, 1, n), -1, 1) * 127).astype(np.int16)
    out = np.zeros((len(v), 4), np.uint8)
    out[:, :3] = np.where(q > 0, q + 128, q + 127).astype(np.uint8)
    return out


def sections(data: bytes) -> dict[str, tuple[int, int]]:
    """Table des sections : nom -> (position, taille)."""
    if len(data) < 8 or struct.unpack_from("<I", data)[0] != MAGIC:
        raise ValueError("ce fichier n'est pas un .primitives_processed valide")
    table = struct.unpack_from("<I", data, len(data) - 4)[0]
    p, end, pos = len(data) - 4 - table, len(data) - 4, 4
    if p < 4:
        raise ValueError("table des sections corrompue")
    out = {}
    while p + 24 <= end:
        size = struct.unpack_from("<I", data, p)[0]
        nlen = struct.unpack_from("<I", data, p + 20)[0]
        name = data[p + 24:p + 24 + nlen].decode("utf-8", "replace")
        out[name] = (pos, size)
        p += 24 + (nlen + 3) // 4 * 4
        pos += (size + 3) // 4 * 4
    return out


def _cstr(data: bytes, pos: int) -> str:
    return data[pos:pos + 64].split(b"\0")[0].decode("latin-1")


class Primitives:
    def __init__(self, data: bytes):
        self.data = data
        self.sections = sections(data)

    def geometry(self, vertices: str, indices: str, streams: list[str] = ()) -> Geometry:
        for name in (vertices, indices):
            if name not in self.sections:
                raise ValueError(f"section « {name} » absente (présentes : {', '.join(self.sections)})")
        d = self.data
        pos, size = self.sections[vertices]
        head = _cstr(d, pos)
        if not head.startswith("BPVT"):
            raise ValueError(f"ancien format de sommets non pris en charge : {head}")
        fmt = _cstr(d, pos + 68)
        if fmt not in FORMATS:
            raise ValueError(f"format de sommets inconnu : {fmt}")
        count = struct.unpack_from("<I", d, pos + 132)[0]
        verts = np.frombuffer(d, FORMATS[fmt], count, pos + 136)

        pos, _ = self.sections[indices]
        ifmt = _cstr(d, pos)
        dt = "<u4" if ifmt == "list32" else "<u2"
        n_idx, n_groups = struct.unpack_from("<II", d, pos + 64)
        idx = np.frombuffer(d, dt, n_idx, pos + 72).astype(np.uint32).reshape(-1, 3)
        gp = pos + 72 + n_idx * (4 if dt == "<u4" else 2)
        groups = [Group(*struct.unpack_from("<4I", d, gp + i * 16)) for i in range(n_groups)]

        geo = Geometry(verts, idx, groups)
        for s in streams:
            if s not in self.sections:
                continue
            pos, size = self.sections[s]
            if s.endswith("uv2"):
                n = struct.unpack_from("<I", d, pos + 132)[0]
                geo.uv2 = np.frombuffer(d, "<f4", n * 2, pos + 136).reshape(-1, 2)
            elif s.endswith("colour"):
                n = struct.unpack_from("<I", d, pos + 132)[0]
                if 136 + n * 4 <= size:
                    geo.colour = np.frombuffer(d, "u1", n * 4, pos + 136).reshape(-1, 4)
        return geo


def _pad(b: bytes) -> bytes:
    return b + b"\0" * (-len(b) % 4)


@dataclass
class Writer:
    parts: list[tuple[str, bytes]] = field(default_factory=list)

    def add(self, name: str, geo: Geometry) -> None:
        """Ajoute `name`.vertices / .indices / .uv2 / .colour."""
        nv = len(geo.vertices)
        if geo.indices.size and int(geo.indices.max()) >= nv:
            raise ValueError("indice de sommet hors limites")
        head, fmt = SKINNED if geo.skinned else RIGID
        body = struct.pack("<68s64sI", head.encode(), fmt.encode(), nv) + geo.vertices.tobytes()
        self.parts.append((f"{name}.vertices", body))
        wide = nv > 0xFFFF
        idx = geo.indices.astype("<u4" if wide else "<u2")
        body = struct.pack("<64sII", b"list32" if wide else b"list", geo.indices.size, len(geo.groups)) + idx.tobytes()
        for g in geo.groups:
            body += struct.pack("<4I", g.start_index, g.primitives, g.start_vertex, g.vertices)
        self.parts.append((f"{name}.indices", body))
        if geo.uv2 is not None:
            self.parts.append((f"{name}.uv2", struct.pack("<68s64sI", b"BPVSuv2", b"set3/uv2pc", nv) + geo.uv2.astype("<f4").tobytes()))
        if geo.colour is not None:
            self.parts.append((f"{name}.colour", struct.pack("<68s64sI", b"BPVScolour", b"colour", nv) + geo.colour.astype("u1").tobytes()))

    def tobytes(self) -> bytes:
        out = [struct.pack("<I", MAGIC)]
        table = []
        for name, body in self.parts:
            out.append(_pad(body))
            raw = name.encode("utf-8")
            table.append(struct.pack("<I16xI", len(body), len(raw)) + _pad(raw))
        t = b"".join(table)
        return b"".join(out) + t + struct.pack("<I", len(t))
