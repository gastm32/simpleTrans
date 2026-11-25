#!/usr/bin/env python3
"""生成插件图标: 蓝底白字「译」, 16/48/128 三尺寸"""
from PIL import Image, ImageDraw, ImageFont
import os

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "public", "icons")
os.makedirs(OUT, exist_ok=True)

BG = (37, 99, 235)      # #2563EB 商务蓝
FG = (255, 255, 255)

# Windows 自带字体, 找不到则退化为几何图形
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\msyhbd.ttc",   # 微软雅黑 Bold
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",   # 黑体
]


def find_font():
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def make(size: int):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    r = max(2, size // 5)  # 圆角
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=r, fill=BG)
    font_path = find_font()
    if font_path:
        try:
            font = ImageFont.truetype(font_path, int(size * 0.62))
            bbox = d.textbbox((0, 0), "译", font=font)
            w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
            d.text(((size - w) / 2 - bbox[0], (size - h) / 2 - bbox[1]), "译", font=font, fill=FG)
        except OSError:
            draw_fallback(d, size)
    else:
        draw_fallback(d, size)
    img.save(os.path.join(OUT, f"icon{size}.png"))
    print(f"icon{size}.png 已生成")


def draw_fallback(d: ImageDraw.ImageDraw, size: int):
    """无字体时: 白色对话气泡形"""
    m = size // 6
    d.rounded_rectangle([m, m, size - m, size - m - size // 5], radius=size // 6, fill=FG)
    d.polygon([(size // 3, size - m - size // 5), (size // 3 + size // 5, size - m), (size // 3 + size // 4, size - m - size // 4)], fill=FG)


for s in (16, 48, 128):
    make(s)
print("全部图标生成完成")
