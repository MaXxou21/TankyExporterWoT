"""Lecture des XML de World of Tanks (binaire « packed » ou texte) et écriture en texte.

Le jeu accepte indifféremment les deux formes : on lit les deux, on écrit du texte lisible.
"""
from __future__ import annotations

import base64
import re
import struct
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

MAGIC = 0x62A14E45


def _num(v: float) -> str:
    if v != 0 and abs(v) < 0.01:
        return f"{v:.9f}"
    return "0.000000" if v == 0 else f"{v:.6f}"


class _Reader:
    def __init__(self, data: bytes):
        self.d = data
        self.p = 5
        self.names: list[str] = []
        while True:
            end = data.index(b"\0", self.p)
            raw = data[self.p:end]
            self.p = end + 1
            if not raw:
                break
            self.names.append(raw.decode("utf-8", "replace"))

    def element(self, el: ET.Element) -> None:
        count, desc = struct.unpack_from("<HI", self.d, self.p)
        self.p += 6
        kids = []
        for _ in range(count):
            kids.append(struct.unpack_from("<HI", self.d, self.p))
            self.p += 6
        base = self.p
        self._value(el, desc, base, 0)
        prev = desc & 0x0FFFFFFF
        for name_idx, kd in kids:
            child = ET.SubElement(el, self.names[name_idx])
            self._value(child, kd, base, prev)
            prev = kd & 0x0FFFFFFF
        self.p = base + prev

    def _value(self, el: ET.Element, desc: int, base: int, start: int) -> None:
        kind, end = desc >> 28, desc & 0x0FFFFFFF
        raw = self.d[base + start:base + end]
        n = len(raw)
        if kind == 0:
            if n:
                self.p = base + start
                self.element(el)
        elif kind == 1:
            el.text = raw.decode("utf-8", "replace")
        elif kind == 2:
            el.text = str(int.from_bytes(raw, "little", signed=True)) if n else "0"
        elif kind == 3:
            vals = struct.unpack(f"<{n // 4}f", raw)
            if len(vals) == 12:
                for i in range(4):
                    ET.SubElement(el, f"row{i}").text = " ".join(_num(v) for v in vals[i * 3:i * 3 + 3])
            else:
                el.text = " ".join(_num(v) for v in vals)
        elif kind == 4:
            el.text = "true" if n and raw[0] == 1 else "false"
        elif kind == 5:
            el.text = base64.b64encode(raw).decode("ascii")
        else:
            raise ValueError(f"type d'élément XML inconnu : {kind}")


def is_packed(data: bytes) -> bool:
    return len(data) >= 5 and struct.unpack_from("<I", data)[0] == MAGIC


_BAD_OPEN = re.compile(r"<(/?)([^\s<>/!?]+)")


def parse(data: bytes, root_name: str = "root") -> ET.Element:
    """Parse un XML WoT, binaire ou texte."""
    if is_packed(data):
        root = ET.Element(root_name)
        _Reader(data).element(root)
        return root
    text = data.decode("utf-8-sig", "replace")
    try:
        return ET.fromstring(text)
    except ET.ParseError:
        # Certains fichiers du client utilisent des balises illégales en XML strict (ex. <7x7>).
        fixed = _BAD_OPEN.sub(lambda m: f"<{m[1]}" + re.sub(r"[^\w.\-:]", "_", m[2] if m[2][0].isalpha() or m[2][0] == "_" else "_" + m[2]), text)
        return ET.fromstring(fixed)


def text(el: ET.Element | None, path: str | None = None, default: str = "") -> str:
    """Texte nettoyé d'un élément (ou d'un sous-élément)."""
    if el is None:
        return default
    node = el.find(path) if path else el
    if node is None or node.text is None:
        return default
    return node.text.strip() or default


def floats(value: str) -> list[float]:
    return [float(x) for x in value.replace(",", " ").split()]


def dumps(root: ET.Element) -> str:
    """Sérialise avec l'indentation (tabulations) attendue par les outils WoT."""
    out: list[str] = []

    def write(el: ET.Element, depth: int) -> None:
        pad = "\t" * depth
        value = escape((el.text or "").strip())
        if len(el) == 0:
            out.append(f"{pad}<{el.tag}>{value}</{el.tag}>")
            return
        out.append(f"{pad}<{el.tag}>{value}")
        for child in el:
            write(child, depth + 1)
        out.append(f"{pad}</{el.tag}>")

    write(root, 0)
    return "\n".join(out) + "\n"
