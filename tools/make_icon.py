#!/usr/bin/env python3
"""生成应用图标 ui/icon.ico（与 ui/favicon.svg 同一视觉：深色圆角底 + 青蓝渐变六边形）。

依赖 Pillow（仅打包 exe 时需要）：
    python tools/make_icon.py
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageOps

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "ui" / "icon.ico"

BG = (7, 10, 15, 255)
STOPS = ((0.0, (89, 240, 255)), (0.55, (56, 201, 255)), (1.0, (124, 107, 255)))

# 单位坐标（与 favicon.svg 的 48 视口一致）
OUTER = [(24, 5.5), (40, 14.75), (40, 33.25), (24, 42.5), (8, 33.25), (8, 14.75)]
INNER = [(24, 14.5), (32.2, 19.25), (32.2, 28.75), (24, 33.5), (15.8, 28.75), (15.8, 19.25)]


def _ramp(offset: float) -> tuple[int, int, int]:
    for i in range(len(STOPS) - 1):
        p0, c0 = STOPS[i]
        p1, c1 = STOPS[i + 1]
        if p0 <= offset <= p1:
            t = (offset - p0) / (p1 - p0) if p1 > p0 else 0.0
            return tuple(int(round(c0[j] + (c1[j] - c0[j]) * t)) for j in range(3))  # type: ignore[return-value]
    return STOPS[-1][1]


def _gradient(size: int) -> Image.Image:
    """左上 → 右下的三段线性渐变。"""
    g = Image.linear_gradient("L").resize((size, size), Image.BICUBIC)
    g = g.rotate(-45, resample=Image.BICUBIC, expand=False)
    g = ImageOps.autocontrast(g)
    luts = [[_ramp(i / 255.0)[ch] for i in range(256)] for ch in range(3)]
    chans = [g.point(lut) for lut in luts]
    return Image.merge("RGB", chans)


def render(size: int = 1024) -> Image.Image:
    k = size / 48.0

    def pts(poly):
        return [(x * k, y * k) for x, y in poly]

    def stroke(draw: ImageDraw.ImageDraw, poly, width: int) -> None:
        """折线描边并在顶点补圆，避免斜接处出现缺口。"""
        draw.line(poly + [poly[0]], fill=255, width=width, joint="curve")
        r = width / 2.0
        for x, y in poly:
            draw.ellipse((x - r, y - r, x + r, y + r), fill=255)

    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    grad = _gradient(size).convert("RGBA")

    # 圆角底
    radius = int(11 * k)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    base = Image.new("RGBA", (size, size), BG)
    canvas.paste(base, (0, 0), mask)

    # 外六边形描边
    ring = Image.new("L", (size, size), 0)
    stroke(ImageDraw.Draw(ring), pts(OUTER), max(1, int(2.4 * k)))
    canvas.paste(grad, (0, 0), ring)

    # 内六边形填充 + 描边
    inner = pts(INNER)
    fill = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(fill).polygon(inner, fill=(72, 229, 255, 40))
    canvas.alpha_composite(fill)

    inner_line = Image.new("L", (size, size), 0)
    stroke(ImageDraw.Draw(inner_line), inner, max(1, int(1.5 * k)))
    canvas.paste(grad, (0, 0), inner_line)

    # 中心圆点
    dot = Image.new("L", (size, size), 0)
    r = 3.3 * k
    cx = cy = size / 2.0
    ImageDraw.Draw(dot).ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)
    canvas.paste(grad, (0, 0), dot)
    return canvas


def main() -> int:
    big = render(1024)
    base = big.resize((256, 256), Image.LANCZOS)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    base.save(OUT, format="ICO", sizes=[(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)])
    print(f"[ok] {OUT} ({OUT.stat().st_size / 1024:.1f} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
