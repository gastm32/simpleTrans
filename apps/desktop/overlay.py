"""
Win32 原生每像素透明 + 鼠标穿透翻译覆盖层（方案 A · 商业级清爽排版）
- 「纯中文 (zh)」模式：
  * 100% 实心不透明原背景色覆盖（彻底根除半透明重影叠字）
  * 严格防压行与碰撞约束（绝不侵占下一行文字）
  * 精准匹配原文字颜色 (fg_rgb)、字号、字重 (light/regular/bold) 与行距
- 「双语 (bi)」模式（桌面软件伴读侧栏，模仿 LunaTranslator / 有道同传）：
  * 原软件界面 100% 清爽不叠字、不遮挡任何按钮与菜单
  * 在目标窗口右侧优雅吸附一条自适应明暗主题的双语对照伴读栏，清晰呈现「原文 + 中文」
- 支持被外部截图工具完整截取
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from typing import Sequence

import win32api
import win32con
import win32gui
from PIL import Image, ImageChops, ImageDraw, ImageFont

from ocr_engine import TextBlock


WDA_EXCLUDEFROMCAPTURE = 0x00000011
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_byte),
        ("BlendFlags", ctypes.c_byte),
        ("SourceConstantAlpha", ctypes.c_byte),
        ("AlphaFormat", ctypes.c_byte),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


_user32 = ctypes.windll.user32
_gdi32 = ctypes.windll.gdi32
_user32.GetDC.argtypes = [wintypes.HWND]
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_user32.ReleaseDC.restype = ctypes.c_int
_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.DeleteDC.argtypes = [wintypes.HDC]
_gdi32.DeleteDC.restype = wintypes.BOOL
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteObject.restype = wintypes.BOOL
_gdi32.CreateDIBSection.restype = wintypes.HBITMAP
_gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC,
    ctypes.POINTER(BITMAPINFO),
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
]
_user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND,
    wintypes.HDC,
    ctypes.POINTER(POINT),
    ctypes.POINTER(SIZE),
    wintypes.HDC,
    ctypes.POINTER(POINT),
    wintypes.COLORREF,
    ctypes.POINTER(BLENDFUNCTION),
    wintypes.DWORD,
]
_user32.UpdateLayeredWindow.restype = wintypes.BOOL
_user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.SetWindowDisplayAffinity.restype = wintypes.BOOL


def exclude_from_capture(hwnd: int) -> bool:
    try:
        return bool(_user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
    except Exception:
        return False


def _get_dpi_scale() -> float:
    try:
        dpi = _user32.GetDpiForSystem()
        if dpi and dpi >= 96:
            return max(1.0, min(2.5, dpi / 96.0))
    except Exception:
        pass
    return 1.25


def push_rgba_to_layered_window(hwnd: int, rgba_img: Image.Image, x: int, y: int) -> None:
    """将 Pillow RGBA 图像以每像素 Alpha 推送到 Win32 分层窗口（C 级预乘 + 严格 GDI 释放）"""
    if not hwnd:
        return
    w, h = rgba_img.size
    if w <= 0 or h <= 0 or w > 8192 or h > 8192:
        return

    if rgba_img.mode != "RGBA":
        rgba_img = rgba_img.convert("RGBA")

    r, g, b, a = rgba_img.split()
    r_pm = ImageChops.multiply(r, a)
    g_pm = ImageChops.multiply(g, a)
    b_pm = ImageChops.multiply(b, a)
    bgra_bytes = Image.merge("RGBA", (b_pm, g_pm, r_pm, a)).tobytes()

    screen_dc = _user32.GetDC(0)
    if not screen_dc:
        return
    mem_dc = _gdi32.CreateCompatibleDC(screen_dc)
    if not mem_dc:
        _user32.ReleaseDC(0, screen_dc)
        return

    hbmp = None
    old_bmp = None
    try:
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0

        bits_ptr = ctypes.c_void_p()
        hbmp = _gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS, ctypes.byref(bits_ptr), None, 0)
        if not hbmp or not bits_ptr.value:
            return

        ctypes.memmove(bits_ptr.value, bgra_bytes, len(bgra_bytes))
        old_bmp = _gdi32.SelectObject(mem_dc, hbmp)

        pt_dst = POINT(int(x), int(y))
        sz = SIZE(int(w), int(h))
        pt_src = POINT(0, 0)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)

        _user32.UpdateLayeredWindow(
            hwnd,
            screen_dc,
            ctypes.byref(pt_dst),
            ctypes.byref(sz),
            mem_dc,
            ctypes.byref(pt_src),
            0,
            ctypes.byref(blend),
            ULW_ALPHA,
        )
    except Exception as e:
        print(f"[trans][Overlay] UpdateLayeredWindow 异常: {e}")
    finally:
        if old_bmp:
            try:
                _gdi32.SelectObject(mem_dc, old_bmp)
            except Exception:
                pass
        if hbmp:
            try:
                _gdi32.DeleteObject(hbmp)
            except Exception:
                pass
        try:
            _gdi32.DeleteDC(mem_dc)
        except Exception:
            pass
        try:
            _user32.ReleaseDC(0, screen_dc)
        except Exception:
            pass


class _FontPool:
    def __init__(self):
        self._cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}
        fonts_dir = r"C:\Windows\Fonts"
        self.regular_path = next(
            (os.path.join(fonts_dir, n) for n in ("msyh.ttc", "simhei.ttf", "arial.ttf") if os.path.exists(os.path.join(fonts_dir, n))),
            None,
        )
        self.bold_path = next(
            (os.path.join(fonts_dir, n) for n in ("msyhbd.ttc", "msyh.ttc", "arialbd.ttf") if os.path.exists(os.path.join(fonts_dir, n))),
            self.regular_path,
        )
        self.light_path = next(
            (os.path.join(fonts_dir, n) for n in ("msyhl.ttc", "msyh.ttc", "arial.ttf") if os.path.exists(os.path.join(fonts_dir, n))),
            self.regular_path,
        )

    def get(self, size: int, bold: bool = False, weight: str | None = None) -> ImageFont.FreeTypeFont:
        sz = max(10, min(68, int(size)))
        wkey = weight if weight in ("light", "regular", "bold") else ("bold" if bold else "regular")
        key = (wkey, sz)
        if key not in self._cache:
            path = self.bold_path if wkey == "bold" else (self.light_path if wkey == "light" else self.regular_path)
            if path:
                self._cache[key] = ImageFont.truetype(path, sz)
            else:
                self._cache[key] = ImageFont.load_default()
        return self._cache[key]


def _wrap_text(text: str, font: ImageFont.FreeTypeFont, max_width: int) -> list[str]:
    """按像素宽度精准折行（中文按字、英文按词）"""
    if max_width <= 24:
        return [text]
    lines: list[str] = []
    for raw_para in text.split("\n"):
        if not raw_para:
            lines.append("")
            continue
        cur = ""
        tokens: list[str] = []
        buf = ""
        for ch in raw_para:
            if ch.isascii() and (ch.isalnum() or ch in "-_'."):
                buf += ch
            else:
                if buf:
                    tokens.append(buf)
                    buf = ""
                tokens.append(ch)
        if buf:
            tokens.append(buf)

        for tok in tokens:
            cand = cur + tok
            if not cur or font.getlength(cand) <= max_width:
                cur = cand
            else:
                lines.append(cur.rstrip())
                cur = tok.lstrip()
        if cur:
            lines.append(cur.rstrip())
    return lines or [text]


class TranslationOverlay:
    """锁定覆盖在目标窗口上方的全透明鼠标穿透层"""

    _class_registered = False
    _class_name = "TransClickThroughOverlay"

    def __init__(self):
        self.hwnd: int = 0
        self.visible: bool = False
        self._fonts = _FontPool()
        self._dpi = _get_dpi_scale()
        self._last_rect: tuple[int, int, int, int] = (0, 0, 0, 0)
        self._ensure_window()

    def _ensure_window(self) -> None:
        hinst = win32api.GetModuleHandle(None)
        if not TranslationOverlay._class_registered:
            wc = win32gui.WNDCLASS()
            wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
            wc.lpfnWndProc = self._wnd_proc
            wc.hInstance = hinst
            wc.lpszClassName = self._class_name
            try:
                win32gui.RegisterClass(wc)
            except Exception:
                pass
            TranslationOverlay._class_registered = True

        ex_style = (
            win32con.WS_EX_LAYERED
            | win32con.WS_EX_TRANSPARENT
            | win32con.WS_EX_TOPMOST
            | win32con.WS_EX_NOACTIVATE
            | win32con.WS_EX_TOOLWINDOW
        )
        self.hwnd = win32gui.CreateWindowEx(
            ex_style,
            self._class_name,
            "trans Overlay",
            win32con.WS_POPUP,
            0,
            0,
            10,
            10,
            0,
            0,
            hinst,
            None,
        )

    @staticmethod
    def _wnd_proc(hwnd, msg, wparam, lparam):
        try:
            if msg == win32con.WM_NCHITTEST:
                return win32con.HTTRANSPARENT
        except Exception:
            pass
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def show_loading(self, win_rect: tuple[int, int, int, int], message: str = "正在翻译当前界面…") -> None:
        x1, y1, x2, y2 = win_rect
        w, h = max(1, x2 - x1), max(1, y2 - y1)
        canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)

        sz = int(round(13 * self._dpi))
        font = self._fonts.get(sz, bold=True)
        tw = int(font.getlength(message))
        pw = tw + int(round(40 * self._dpi))
        ph = int(round(34 * self._dpi))
        px = max(8, (w - pw) // 2)
        py = int(round(14 * self._dpi))
        draw.rounded_rectangle(
            (px, py, px + pw, py + ph),
            radius=ph // 2,
            fill=(15, 23, 42, 235),
            outline=(56, 189, 248, 190),
            width=max(1, int(round(1.2 * self._dpi))),
        )
        dr = max(4, int(round(4 * self._dpi)))
        dcx = px + int(round(16 * self._dpi))
        dcy = py + ph // 2
        draw.ellipse((dcx - dr, dcy - dr, dcx + dr, dcy + dr), fill=(56, 189, 248, 255))
        bbox = draw.textbbox((0, 0), message, font=font)
        th = bbox[3] - bbox[1]
        draw.text((px + int(round(28 * self._dpi)), py + (ph - th) // 2 - bbox[1]), message, font=font, fill=(248, 250, 252, 255))

        self._commit(canvas, x1, y1, w, h)

    def compose_blocks_image(
        self,
        w: int,
        h: int,
        blocks: Sequence[TextBlock],
        mode: str,
        opacity: float = 0.96,
        status_banner: str = "",
    ) -> Image.Image:
        """
        将所有翻译块合成为透明 RGBA 图层（独立于 Win32 提交，便于直接导出视觉验收图）：
        - mode == "zh": 100% 实心不透明原背景原位替换，绝不重影、绝不压行
        - mode == "bi": 右侧吸附「双语伴读侧栏」，原界面 100% 清爽不叠字
        """
        canvas = Image.new("RGBA", (max(1, w), max(1, h)), (0, 0, 0, 0))
        draw = ImageDraw.Draw(canvas)

        valid_blocks = [b for b in blocks if (b.translation or "").strip()]

        if mode == "zh":
            self._render_zh_in_place(draw, valid_blocks, w, h)
        elif mode == "bi":
            self._render_bilingual_companion_sidebar(draw, valid_blocks, w, h, opacity)

        if status_banner:
            sz = int(round(12 * self._dpi))
            font = self._fonts.get(sz, bold=True)
            tw = int(font.getlength(status_banner))
            pw, ph = tw + 28, int(round(28 * self._dpi))
            px = max(8, (w - pw) // 2)
            py = 12
            draw.rounded_rectangle(
                (px, py, px + pw, py + ph),
                radius=ph // 2,
                fill=(15, 23, 42, 230),
                outline=(248, 113, 113, 210),
                width=1,
            )
            bbox = draw.textbbox((0, 0), status_banner, font=font)
            th = bbox[3] - bbox[1]
            draw.text((px + 14, py + (ph - th) // 2 - bbox[1]), status_banner, font=font, fill=(254, 226, 226, 255))

        return canvas

    def render_blocks(
        self,
        win_rect: tuple[int, int, int, int],
        blocks: Sequence[TextBlock],
        mode: str,
        opacity: float = 0.96,
        status_banner: str = "",
    ) -> None:
        if mode == "en":
            self.hide()
            return
        x1, y1, x2, y2 = win_rect
        w, h = max(1, x2 - x1), max(1, y2 - y1)
        canvas = self.compose_blocks_image(w, h, blocks, mode, opacity, status_banner)
        self._commit(canvas, x1, y1, w, h)

    # ---------- 模式 1：纯中文原位汉化（100% 不透明无重影 + 严格不压下一行） ----------

    def _render_zh_in_place(
        self,
        draw: ImageDraw.ImageDraw,
        blocks: list[TextBlock],
        canvas_w: int,
        canvas_h: int,
    ) -> None:
        ordered = sorted(blocks, key=lambda b: (b.y1, b.x1))
        placed: list[tuple[int, int, int, int]] = []

        for idx, blk in enumerate(ordered):
            zh = blk.translation.strip()
            if not zh:
                continue

            # 计算垂直方向安全下边界：绝不允许侵占同一列下方下一个文本块！
            max_y2 = canvas_h - 2
            for nxt in ordered[idx + 1 :]:
                if nxt.y1 <= blk.y1:
                    continue
                # 若水平有交集，说明 nxt 就在当前块正下方
                h_overlap = min(blk.x2 + 24, nxt.x2) - max(blk.x1 - 4, nxt.x1)
                if h_overlap > 0:
                    max_y2 = min(max_y2, max(blk.y2 + 2, nxt.y1 - 2))
                    break

            pad_x = 3
            pad_y = 2
            bx1 = max(0, blk.x1 - pad_x)
            by1 = max(0, blk.y1 - pad_y)
            bx2 = min(canvas_w - 1, blk.x2 + pad_x)
            by2 = min(max_y2, blk.y2 + pad_y)

            # 同样检查不要与右边同行的下一个控件重叠
            max_x2 = canvas_w - 2
            for other in ordered:
                if other is blk:
                    continue
                v_overlap = min(by2, other.y2) - max(by1, other.y1)
                if v_overlap > 2 and other.x1 > blk.x2:
                    max_x2 = min(max_x2, max(bx2, other.x1 - 4))

            box_w = max(20, bx2 - bx1)
            box_h = max(14, by2 - by1)
            # 极窄小图标区域（< 36px 且单行）坚决跳过，不把中文挤成难看竖排小字
            if blk.kind == "ui" and box_w < 36 and len(zh) > 2:
                continue

            base_size = max(11, min(60, int(round(blk.line_height * 1.04))))
            wgt = blk.weight or "regular"
            chosen_font = self._fonts.get(base_size, weight=wgt)
            chosen_lines = [zh]
            line_step = blk.line_step if blk.line_step >= base_size else int(round(base_size * 1.28))

            if blk.kind == "ui":
                # UI 单行元素：严格限高在原行高内，宽度最多用到 max_x2，绝不压下一行！
                avail_w = max(box_w, max_x2 - bx1)
                for sz in range(base_size, 10, -1):
                    f = self._fonts.get(sz, weight=wgt)
                    tw = f.getlength(zh)
                    if tw <= avail_w - 4:
                        chosen_font = f
                        chosen_lines = [zh]
                        line_step = int(round(sz * 1.20))
                        # 仅当中文略宽于原英文时适度向右扩展至不碰右边元素
                        bx2 = min(max_x2, max(bx2, bx1 + int(tw) + 8))
                        box_w = bx2 - bx1
                        break
                else:
                    chosen_font = self._fonts.get(11, weight=wgt)
                    # 超长则截断加省略号，宁可简洁也不溢出盖住旁边控件
                    trimmed = zh
                    while len(trimmed) > 2 and chosen_font.getlength(trimmed + "…") > avail_w - 4:
                        trimmed = trimmed[:-1]
                    chosen_lines = [trimmed + ("…" if trimmed != zh else "")]
                    line_step = 14
            else:
                avail_h = max(box_h, max_y2 - by1)
                min_sz = max(11, int(base_size * 0.72))
                for sz in range(base_size, min_sz - 1, -1):
                    f = self._fonts.get(sz, weight=wgt)
                    lines = _wrap_text(zh, f, max(44, box_w - 6))
                    step = blk.line_step if (sz == base_size and blk.line_step >= sz) else int(round(sz * 1.32))
                    if len(lines) * step <= avail_h:
                        chosen_font = f
                        chosen_lines = lines
                        line_step = step
                        break
                else:
                    chosen_font = self._fonts.get(min_sz, weight=wgt)
                    lines = _wrap_text(zh, chosen_font, max(44, box_w - 6))
                    step = int(round(min_sz * 1.30))
                    max_lines = max(1, avail_h // max(1, step))
                    if len(lines) > max_lines:
                        lines = lines[:max_lines]
                        lines[-1] = lines[-1][:-1] + "…" if len(lines[-1]) > 1 else lines[-1]
                    chosen_lines = lines
                    line_step = step

                need_h = len(chosen_lines) * line_step + 4
                if need_h > box_h:
                    by2 = min(max_y2, by1 + need_h)
                    box_h = by2 - by1

            rect = (bx1, by1, bx2, by2)
            # 最终兜底碰撞检查：若与已绘区域大面积冲突则跳过防叠字
            conflict = False
            for px1, py1, px2, py2 in placed:
                ix = max(0, min(bx2, px2) - max(bx1, px1))
                iy = max(0, min(by2, py2) - max(by1, py1))
                if ix * iy > (box_w * box_h) * 0.35:
                    conflict = True
                    break
            if conflict:
                continue
            placed.append(rect)

            # 100% 实心不透明原背景色擦除底层英文 -> 零半透明重影！
            r, g, b = blk.bg_rgb
            fr, fg, fb = blk.fg_rgb
            draw.rounded_rectangle(rect, radius=3, fill=(r, g, b, 255))

            # 用 textbbox 精准基线对齐
            first_bbox = draw.textbbox((0, 0), chosen_lines[0], font=chosen_font)
            total_text_h = (len(chosen_lines) - 1) * line_step + (first_bbox[3] - first_bbox[1])
            ty = by1 + max(0, (box_h - total_text_h) // 2) - first_bbox[1]
            for ln in chosen_lines:
                draw.text((bx1 + 3, ty), ln, font=chosen_font, fill=(fr, fg, fb, 255))
                ty += line_step

    # ---------- 模式 2：桌面双语伴读侧栏（方案 A · 原界面 100% 清爽不叠字） ----------

    def _render_bilingual_companion_sidebar(
        self,
        draw: ImageDraw.ImageDraw,
        blocks: list[TextBlock],
        canvas_w: int,
        canvas_h: int,
        opacity: float,
    ) -> None:
        if not blocks:
            return

        # 过滤重复条目，按屏幕阅读顺序组织（正文/标题优先展示，短单字碎片放后面）
        seen_src: set[str] = set()
        entries: list[TextBlock] = []
        for b in sorted(blocks, key=lambda it: (it.y1, it.x1)):
            src = b.text.strip()
            zh = b.translation.strip()
            if not src or not zh or src == zh or src.lower() in seen_src:
                continue
            # 跳过纯 1 个很短的菜单杂项（仅当整屏条目很多时优先展示句子/标题）
            seen_src.add(src.lower())
            entries.append(b)

        if not entries:
            return

        # 判断目标窗口整体明暗主题，自动适配浅色/暗色极简卡片风格
        dark_votes = sum(1 for b in entries if b.is_dark)
        is_dark = dark_votes > len(entries) / 2

        S = self._dpi
        margin_r = int(round(16 * S))
        margin_t = int(round(52 * S))
        margin_b = int(round(20 * S))
        panel_w = min(int(canvas_w * 0.38), max(int(round(320 * S)), int(round(380 * S))))
        if panel_w > canvas_w - 40:
            panel_w = max(240, canvas_w - 24)
        panel_h = max(180, canvas_h - margin_t - margin_b)
        px1 = max(12, canvas_w - panel_w - margin_r)
        py1 = margin_t
        px2 = px1 + panel_w
        py2 = min(canvas_h - 10, py1 + panel_h)

        # 主题配色（100% 实心卡片，彻底消除底层文字透出造成的脏乱重影）
        panel_alpha = 255
        if is_dark:
            bg_col = (15, 23, 42, panel_alpha)
            head_bg = (30, 41, 59, panel_alpha)
            border_col = (51, 65, 85, 235)
            div_col = (30, 41, 59, 220)
            title_fg = (248, 250, 252, 255)
            sub_fg = (148, 163, 184, 255)
            en_fg = (148, 163, 184, 255)
            zh_fg = (241, 245, 249, 255)
            accent = (56, 189, 248, 255)
            shadow = (2, 6, 23, 110)
        else:
            bg_col = (255, 255, 255, panel_alpha)
            head_bg = (248, 250, 252, panel_alpha)
            border_col = (226, 232, 240, 245)
            div_col = (241, 245, 249, 255)
            title_fg = (15, 23, 42, 255)
            sub_fg = (100, 116, 139, 255)
            en_fg = (100, 116, 139, 255)
            zh_fg = (15, 23, 42, 255)
            accent = (37, 99, 235, 255)
            shadow = (15, 23, 42, 42)

        rad = int(round(12 * S))
        # 柔和投影 + 卡片底板
        sh_off = int(round(4 * S))
        draw.rounded_rectangle((px1 + sh_off, py1 + sh_off, px2 + sh_off, py2 + sh_off), radius=rad, fill=shadow)
        draw.rounded_rectangle((px1, py1, px2, py2), radius=rad, fill=bg_col, outline=border_col, width=max(1, int(round(1.1 * S))))

        # 顶部精简标题栏
        head_h = int(round(40 * S))
        draw.rounded_rectangle((px1 + 1, py1 + 1, px2 - 1, py1 + head_h), radius=rad, fill=head_bg)
        draw.rectangle((px1 + 1, py1 + head_h - rad, px2 - 1, py1 + head_h), fill=head_bg)
        draw.line((px1 + 1, py1 + head_h, px2 - 1, py1 + head_h), fill=border_col, width=1)

        f_head = self._fonts.get(int(round(13 * S)), bold=True)
        f_meta = self._fonts.get(int(round(10.5 * S)), weight="regular")
        f_en = self._fonts.get(int(round(11.5 * S)), weight="regular")
        f_zh = self._fonts.get(int(round(13.5 * S)), weight="regular")

        dot_r = max(4, int(round(4 * S)))
        dcx = px1 + int(round(16 * S))
        dcy = py1 + head_h // 2
        draw.ellipse((dcx - dot_r, dcy - dot_r, dcx + dot_r, dcy + dot_r), fill=accent)

        h_txt = "trans · 双语伴读"
        hb = draw.textbbox((0, 0), h_txt, font=f_head)
        draw.text((px1 + int(round(28 * S)), py1 + (head_h - (hb[3] - hb[1])) // 2 - hb[1]), h_txt, font=f_head, fill=title_fg)

        meta_txt = f"{len(entries)} 条 · 按住 Alt 暂隐"
        mb = draw.textbbox((0, 0), meta_txt, font=f_meta)
        mw = mb[2] - mb[0]
        draw.text(
            (px2 - int(round(14 * S)) - mw, py1 + (head_h - (mb[3] - mb[1])) // 2 - mb[1]),
            meta_txt,
            font=f_meta,
            fill=sub_fg,
        )

        # 内容区逐条排版
        pad_x = int(round(15 * S))
        inner_w = panel_w - pad_x * 2
        en_step = int(round(16 * S))
        zh_step = int(round(20 * S))
        item_gap = int(round(11 * S))
        footer_reserve = int(round(28 * S))
        cur_y = py1 + head_h + int(round(12 * S))

        shown = 0
        for idx, blk in enumerate(entries):
            en_lines = _wrap_text(blk.text.strip(), f_en, inner_w)
            if len(en_lines) > 2:
                en_lines = en_lines[:2]
                en_lines[-1] = en_lines[-1].rstrip() + "…"
            zh_lines = _wrap_text(blk.translation.strip(), f_zh, inner_w - int(round(10 * S)))
            if len(zh_lines) > 4:
                zh_lines = zh_lines[:4]
                zh_lines[-1] = zh_lines[-1].rstrip() + "…"

            item_h = len(en_lines) * en_step + int(round(4 * S)) + len(zh_lines) * zh_step + item_gap
            if cur_y + item_h > py2 - footer_reserve:
                break

            # 浅灰原文
            for ln in en_lines:
                draw.text((px1 + pad_x, cur_y), ln, font=f_en, fill=en_fg)
                cur_y += en_step

            cur_y += int(round(3 * S))
            # 蓝色左竖线 + 清晰中文
            bar_top = cur_y + int(round(2 * S))
            bar_bot = cur_y + len(zh_lines) * zh_step - int(round(3 * S))
            bar_w = max(2, int(round(2.5 * S)))
            draw.rounded_rectangle((px1 + pad_x, bar_top, px1 + pad_x + bar_w, max(bar_top + 6, bar_bot)), radius=2, fill=accent)

            zh_x = px1 + pad_x + bar_w + int(round(7 * S))
            for ln in zh_lines:
                draw.text((zh_x, cur_y), ln, font=f_zh, fill=zh_fg)
                cur_y += zh_step

            shown += 1
            cur_y += int(round(6 * S))
            if idx < len(entries) - 1 and cur_y + 10 < py2 - footer_reserve:
                draw.line((px1 + pad_x, cur_y, px2 - pad_x, cur_y), fill=div_col, width=1)
            cur_y += int(round(7 * S))

        # 底部提示（若有更多条目）
        rem = len(entries) - shown
        foot_txt = f"还有 {rem} 条未展开 · 滚动页面后自动同步" if rem > 0 else "滚动页面停顿后自动同步最新译文"
        fb = draw.textbbox((0, 0), foot_txt, font=f_meta)
        fw = fb[2] - fb[0]
        draw.text((px1 + (panel_w - fw) // 2, py2 - int(round(22 * S))), foot_txt, font=f_meta, fill=sub_fg)

    def _commit(self, canvas: Image.Image, x: int, y: int, w: int, h: int) -> None:
        self._last_rect = (x, y, x + w, y + h)
        push_rgba_to_layered_window(self.hwnd, canvas, x, y)
        if not self.visible:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
            win32gui.SetWindowPos(
                self.hwnd,
                win32con.HWND_TOPMOST,
                x,
                y,
                w,
                h,
                win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
            )
            self.visible = True

    def hide(self) -> None:
        if self.visible and self.hwnd:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
            self.visible = False

    def destroy(self) -> None:
        if self.hwnd:
            try:
                win32gui.DestroyWindow(self.hwnd)
            except Exception:
                pass
            self.hwnd = 0
            self.visible = False
