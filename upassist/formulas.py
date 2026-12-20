"""Bounded, local typesetting for common LaTeX math. No TeX engine or commands."""
from dataclasses import dataclass
from math import ceil
import re

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter

SYMBOLS = dict(zip(
    "alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma tau "
    "upsilon phi chi psi omega Gamma Delta Theta Lambda Xi Pi Sigma Phi Psi Omega".split(),
    "αβγδεζηθικλμνξοπρστυφχψωΓΔΘΛΞΠΣΦΨΩ"))
SYMBOLS.update(dict(
    int="∫", iint="∬", oint="∮", sum="∑", prod="∏", infty="∞", partial="∂", nabla="∇",
    cdot="·", times="×", div="÷", pm="±", mp="∓", neq="≠", ne="≠", leq="≤", geq="≥",
    le="≤", ge="≥", approx="≈", equiv="≡", sim="∼", propto="∝", to="→", rightarrow="→",
    Rightarrow="⇒", implies="⇒", leftarrow="←", iff="⇔", forall="∀", exists="∃",
    notin="∉", subset="⊂", subseteq="⊆", cup="∪", cap="∩", emptyset="∅", mid="│",
    vert="|", Vert="‖", ldots="…", cdots="⋯", dots="…", varepsilon="ε", varphi="φ",
    quad="  ", qquad="    ", left="", right="", displaystyle="", limits="", angle="∠"))
SYMBOLS.update({"in": "∈", ",": " ", "!": "", ";": " ", ":": " ", " ": " ",
                "{": "{", "}": "}", "|": "‖", "%": "%", "$": "$", "_": "_"})
OPERATORS = set("sin cos tan cot sec csc arcsin arccos arctan log ln exp max min lim sup inf det Pr arg".split())
TOKEN = re.compile(r"\\[a-zA-Z]+|\\.|.", re.S)


@dataclass
class Box:
    width: float
    height: float
    # Positioned glyphs and line segments, relative to the top left.
    marks: list

    def place(self, box, x, y):
        self.marks.extend((a+x, b+y, text, size) for a, b, text, size in box.marks)


def glyph(text, size):
    font = QFont("Cambria Math")
    font.setPixelSize(size)
    fm = QFontMetricsF(font)
    return Box(fm.horizontalAdvance(text), fm.height(), [(0, fm.ascent(), text, font)])


def row(items):
    height = max((i.height for i in items), default=0)
    line = Box(0, height, [])
    for item in items:
        line.place(item, line.width, (height-item.height)/2)
        line.width += item.width
    return line


def matrix(source, kind, size, depth):
    grid = [[Parser(cell.strip()).line(size, depth+1) for cell in line.split("&")]
            for line in source.split(r"\\") if line.strip()]
    if not grid or len(grid) > 32 or max(map(len, grid)) > 32:
        raise ValueError
    widths = [max(c[j].width for c in grid if len(c) > j) + 12 for j in range(max(map(len, grid)))]
    body = Box(sum(widths), 0, [])
    for cells in grid:
        height = max(c.height for c in cells) + 3
        x = 0
        for cell, width in zip(cells, widths):
            body.place(cell, x+(width-cell.width)/2, body.height+(height-cell.height)/2)
            x += width
        body.height += height
    brackets = {"pmatrix": "()", "bmatrix": "[]", "vmatrix": "||", "Vmatrix": "‖‖",
                "Bmatrix": "{}", "cases": "{ "}.get(kind)
    if not brackets:
        return body
    big = min(180, max(size, int(body.height * .92)))
    return row([glyph(brackets[0], big), body, glyph(brackets[1], big)])


class Parser:
    def __init__(self, source):
        self.source = source
        self.pos = 0

    def token(self):
        match = TOKEN.match(self.source, self.pos)
        if not match:
            raise ValueError
        self.pos = match.end()
        return match[0]

    def atom(self, size, depth):
        if depth > 24:
            raise ValueError
        t = self.token()
        if t == "{":
            return self.line(size, depth+1, True)
        if t == "}":
            raise ValueError
        if not t.startswith("\\"):
            return glyph(t, size)
        cmd = t[1:]
        if cmd in ("frac", "dfrac", "tfrac", "binom"):
            a, b = [self.atom(max(11, size-2), depth+1) for _ in range(2)]
            box = Box(max(a.width, b.width)+8, a.height+b.height+4, [])
            box.place(a, (box.width-a.width)/2, 0)
            box.place(b, (box.width-b.width)/2, a.height+4)
            if cmd == "binom":
                return row([glyph("(", size*2), box, glyph(")", size*2)])
            box.marks.append((1, a.height+2, None, box.width-2))
            return box
        if cmd in ("sqrt", "bar", "overline", "hat", "vec"):
            body = self.atom(size, depth+1)
            sign = glyph("√", max(size, int(body.height*.95))) if cmd == "sqrt" else glyph("", size)
            box = Box(sign.width+body.width+3, max(sign.height, body.height)+4, [])
            box.place(sign, 0, 2)
            box.place(body, sign.width, 4)
            if cmd in ("hat", "vec"):
                box.place(glyph("ˆ" if cmd == "hat" else "→", 11), body.width/2-4, -3)
            else:
                box.marks.append((sign.width, 3, None, body.width+2))
            return box
        if cmd == "begin":
            match = re.match(r"\{([pbBvV]?matrix|cases|aligned)\}", self.source[self.pos:])
            if not match:
                raise ValueError
            end = r"\end" + match[0]
            start = self.pos+match.end()
            stop = self.source.index(end, start)
            self.pos = stop+len(end)
            return matrix(self.source[start:stop], match[1], size, depth)
        if cmd in ("text", "mathrm", "mathbf", "operatorname", "mathbb", "mathcal", "mathit"):
            return self.atom(size, depth+1)
        if cmd in OPERATORS:
            return glyph(cmd, size)
        if cmd not in SYMBOLS:
            raise ValueError
        return glyph(SYMBOLS[cmd], size+5 if cmd in ("int", "sum", "prod") else size)

    def line(self, size, depth=0, group=False):
        items = []
        while self.pos < len(self.source):
            if group and self.source[self.pos] == "}":
                self.pos += 1
                return row(items)
            base = self.atom(size, depth)
            scripts = {}
            while self.source[self.pos:self.pos+1] in ("^", "_"):
                kind = self.token()
                scripts[kind] = self.atom(max(10, round(size*.73)), depth+1)
            if scripts:
                margin = max(i.height for i in scripts.values())*.55
                box = Box(base.width+max(i.width for i in scripts.values()), base.height+2*margin, [])
                box.place(base, 0, margin)
                for kind, script in scripts.items():
                    box.place(script, base.width, 0 if kind == "^" else box.height-script.height)
                base = box
            items.append(base)
        if group:
            raise ValueError
        return row(items)


def formula(source, dark, display):
    """Return None for unsupported or oversized expressions so source remains visible."""
    if len(source) > 1500:
        return None
    try:
        box = Parser(source.strip()).line(19 if display else 16)
    except (ValueError, RecursionError):
        return None
    w, h = ceil(box.width)+8, ceil(box.height)+8
    if not box.width or w > 4096 or h > 1000 or w*h > 600000:
        return None
    image = QImage(w*2, h*2, QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(2)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setPen(QColor("#f3f5ff" if dark else "#191e36"))
    painter.translate(4, 4)
    for x, y, text, data in box.marks:
        if text is None:
            painter.drawLine(QPointF(x,y), QPointF(x+data,y))
        else:
            painter.setFont(data)
            painter.drawText(QPointF(x,y), text)
    painter.end()
    return image
