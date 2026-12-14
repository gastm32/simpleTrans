"""
唯一悬浮三态主控胶囊按钮（高 DPI 自适应大尺寸厚实版）：
[ ● |  EN  |  双语  |  中  |  ↻  ⚙  —  ✕ ]
- 自动按系统 DPI (100% / 125% / 150% / 200%) 等比放大，不再细小难按
- WS_EX_NOACTIVATE + WM_MOUSEACTIVATE(MA_NOACTIVATE)：点击按钮绝不抢占目标软件/浏览器焦点
- WDA_EXCLUDEFROMCAPTURE：悬浮按钮本身绝不会被 OCR 截到
- 支持：隐藏到系统托盘（点 ✕ 或 Alt+H，点击右下角托盘图标随时恢复）、折叠为悬浮大圆球、任意拖拽、右键菜单
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import os
from typing import Callable

import win32api
import win32con
import win32gui
from PIL import Image, ImageDraw, ImageFont

from overlay import exclude_from_capture, push_rgba_to_layered_window


MA_NOACTIVATE = 3
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEMOVE = 0x0200
WM_RBUTTONUP = 0x0205
WM_MOUSELEAVE = 0x02A3
WM_MOUSEACTIVATE = 0x0021

# 右键菜单命令 ID
CMD_TOGGLE_ENABLED = 1000
CMD_MODE_EN = 1001
CMD_MODE_BI = 1002
CMD_MODE_ZH = 1003
CMD_REFRESH = 1004
CMD_SNIP = 1005
CMD_HIDE = 1007
CMD_SETTINGS = 1008
CMD_QUIT = 1009


class TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("hwndTrack", wintypes.HWND),
        ("dwHoverTime", wintypes.DWORD),
    ]


_user32 = ctypes.windll.user32


def get_system_dpi_scale() -> float:
    """获取 Windows 当前系统 DPI 缩放倍数（如 1.0 / 1.25 / 1.5 / 2.0）"""
    try:
        dpi = _user32.GetDpiForSystem()
        if dpi and dpi >= 96:
            return max(1.0, min(2.5, dpi / 96.0))
    except Exception:
        pass
    try:
        hdc = _user32.GetDC(0)
        dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)  # LOGPIXELSX
        _user32.ReleaseDC(0, hdc)
        if dpi and dpi >= 96:
            return max(1.0, min(2.5, dpi / 96.0))
    except Exception:
        pass
    return 1.25


class _PillTooltip:
    """悬浮按钮专属中文提示泡（每像素抗锯齿、鼠标穿透、绝不抢焦点、截屏免疫）"""

    _class_registered = False
    _class_name = "TransPillTooltip"

    def __init__(self, dpi: float, font_path: str | None):
        self.dpi = dpi
        self.font_path = font_path
        self.hwnd: int = 0
        self.visible: bool = False
        self._last_text: str = ""
        self._create_window()

    def _create_window(self) -> None:
        hinst = win32api.GetModuleHandle(None)
        if not _PillTooltip._class_registered:
            wc = win32gui.WNDCLASS()
            wc.lpfnWndProc = self._wnd_proc
            wc.hInstance = hinst
            wc.lpszClassName = self._class_name
            try:
                win32gui.RegisterClass(wc)
            except Exception:
                pass
            _PillTooltip._class_registered = True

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
            "trans Tooltip",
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
        exclude_from_capture(self.hwnd)

    @staticmethod
    def _wnd_proc(hwnd, msg, wparam, lparam):
        if msg == win32con.WM_NCHITTEST:
            return win32con.HTTRANSPARENT
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def show_at(self, text: str, anchor_cx: int, pill_top: int, pill_bottom: int) -> None:
        if not self.hwnd or not text:
            return
        S = 2
        font_sz = max(12, int(round(12.5 * self.dpi * S)))
        font = ImageFont.truetype(self.font_path, font_sz) if self.font_path else ImageFont.load_default()

        dummy = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
        bbox = dummy.textbbox((0, 0), text, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]

        pad_x = int(round(12 * self.dpi * S))
        pad_y = int(round(7 * self.dpi * S))
        w_s = tw + pad_x * 2 + 4 * S
        h_s = th + pad_y * 2 + 4 * S
        w = max(40, int(round(w_s / S)))
        h = max(24, int(round(h_s / S)))

        img = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        r = int(round(8 * self.dpi * S))
        m = 2 * S
        # 微阴影 + 深色高对比提示泡
        draw.rounded_rectangle((m, m + 2 * S, w * S - m, h * S - m + S), radius=r, fill=(2, 6, 23, 90))
        draw.rounded_rectangle(
            (m, m, w * S - m, h * S - m),
            radius=r,
            fill=(15, 23, 42, 245),
            outline=(56, 189, 248, 175),
            width=max(2, int(round(1.1 * self.dpi * S))),
        )
        tx = (w * S - tw) / 2 - bbox[0]
        ty = (h * S - th) / 2 - bbox[1]
        draw.text((tx, ty), text, font=font, fill=(248, 250, 252, 255))

        final_img = img.resize((w, h), Image.Resampling.LANCZOS)

        # 智能定位：默认在按钮正下方，靠屏幕底边时自动翻到正上方，左右防溢出
        vx = _user32.GetSystemMetrics(76)
        vy = _user32.GetSystemMetrics(77)
        vw = _user32.GetSystemMetrics(78) or win32api.GetSystemMetrics(0)
        vh = _user32.GetSystemMetrics(79) or win32api.GetSystemMetrics(1)
        gap = int(round(6 * self.dpi))
        px = max(vx + 8, min(vx + vw - w - 8, anchor_cx - w // 2))
        py = pill_bottom + gap
        if py + h > vy + vh - 8:
            py = max(vy + 8, pill_top - h - gap)

        push_rgba_to_layered_window(self.hwnd, final_img, px, py)
        if not self.visible:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
            win32gui.SetWindowPos(
                self.hwnd,
                win32con.HWND_TOPMOST,
                px,
                py,
                w,
                h,
                win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
            )
            self.visible = True
        self._last_text = text

    def hide(self) -> None:
        if self.visible and self.hwnd:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
            self.visible = False
            self._last_text = ""

    def destroy(self) -> None:
        if self.hwnd:
            try:
                win32gui.DestroyWindow(self.hwnd)
            except Exception:
                pass
            self.hwnd = 0
            self.visible = False


class FloatingPillBar:
    _class_registered = False
    _class_name = "TransFloatingPillBarV2"

    # 逻辑像素基础尺寸（左侧电源总开关 + 三态切换 + 右侧 刷新 / 设置 / 隐藏到托盘）
    BASE_EXP_W = 392
    BASE_EXP_H = 58
    BASE_COL_W = 62
    BASE_COL_H = 62

    def __init__(
        self,
        initial_mode: str = "en",
        enabled: bool = True,
        x: int | None = None,
        y: int | None = None,
        collapsed: bool = False,
        hidden: bool = False,
        on_toggle_enabled: Callable[[], None] | None = None,
        on_mode_select: Callable[[str], None] | None = None,
        on_refresh: Callable[[], None] | None = None,
        on_snip: Callable[[], None] | None = None,
        on_hide: Callable[[], None] | None = None,
        on_settings: Callable[[], None] | None = None,
        on_quit: Callable[[], None] | None = None,
        on_position_changed: Callable[[int, int, bool], None] | None = None,
    ):
        self.dpi = get_system_dpi_scale()
        self.EXP_W = int(round(self.BASE_EXP_W * self.dpi))
        self.EXP_H = int(round(self.BASE_EXP_H * self.dpi))
        self.COL_W = int(round(self.BASE_COL_W * self.dpi))
        self.COL_H = int(round(self.BASE_COL_H * self.dpi))

        self.mode: str = initial_mode if initial_mode in ("en", "bi", "zh") else "en"
        self.enabled: bool = bool(enabled)
        self.collapsed: bool = collapsed
        self.visible: bool = not hidden
        self.engine_state: str = "idle"  # "idle" | "browser" | "desktop" | "busy" | "error"
        self.hover_id: str | None = None

        self.on_toggle_enabled = on_toggle_enabled
        self.on_mode_select = on_mode_select
        self.on_refresh = on_refresh
        self.on_snip = on_snip
        self.on_hide = on_hide
        self.on_settings = on_settings
        self.on_quit = on_quit
        self.on_position_changed = on_position_changed

        sw = win32api.GetSystemMetrics(0)
        sh = win32api.GetSystemMetrics(1)
        cur_w, cur_h = self._cur_size()
        default_x = max(20, sw - cur_w - int(28 * self.dpi))
        default_y = int(26 * self.dpi)
        self.x = int(x) if x is not None else default_x
        self.y = int(y) if y is not None else default_y
        # 防止保存的坐标跑出屏幕外
        self.x = max(-cur_w // 2, min(sw - cur_w // 2, self.x))
        self.y = max(0, min(sh - cur_h, self.y))

        self._dragging = False
        self._drag_moved = False
        self._drag_start_cursor = (0, 0)
        self._drag_start_win = (0, 0)
        self._tracking_leave = False
        self._hit_boxes: list[tuple[str, tuple[int, int, int, int]]] = []

        fonts_dir = r"C:\Windows\Fonts"
        self._font_reg_path = next(
            (os.path.join(fonts_dir, n) for n in ("msyh.ttc", "arial.ttf") if os.path.exists(os.path.join(fonts_dir, n))),
            None,
        )
        self._font_bold_path = next(
            (os.path.join(fonts_dir, n) for n in ("msyhbd.ttc", "msyh.ttc", "arialbd.ttf") if os.path.exists(os.path.join(fonts_dir, n))),
            self._font_reg_path,
        )

        self.hwnd: int = 0
        self._tooltip = _PillTooltip(self.dpi, self._font_reg_path)
        self._create_window()
        self.redraw()
        if not self.visible:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)

    def _s(self, v: float) -> int:
        return int(round(v * self.dpi))

    def _font(self, logical_px: float, bold: bool = True, oversample: int = 2) -> ImageFont.FreeTypeFont:
        px = max(12, int(round(logical_px * self.dpi * oversample)))
        path = self._font_bold_path if bold else self._font_reg_path
        if path:
            return ImageFont.truetype(path, px)
        return ImageFont.load_default()

    def _create_window(self) -> None:
        hinst = win32api.GetModuleHandle(None)
        if not FloatingPillBar._class_registered:
            wc = win32gui.WNDCLASS()
            wc.style = win32con.CS_HREDRAW | win32con.CS_VREDRAW
            wc.lpfnWndProc = self._global_wnd_proc
            wc.hInstance = hinst
            wc.hCursor = win32gui.LoadCursor(0, win32con.IDC_ARROW)
            wc.lpszClassName = self._class_name
            try:
                win32gui.RegisterClass(wc)
            except Exception:
                pass
            FloatingPillBar._class_registered = True

        ex_style = (
            win32con.WS_EX_LAYERED
            | win32con.WS_EX_TOPMOST
            | win32con.WS_EX_NOACTIVATE
            | win32con.WS_EX_TOOLWINDOW
        )
        w, h = self._cur_size()
        self.hwnd = win32gui.CreateWindowEx(
            ex_style,
            self._class_name,
            "trans Mode Switcher",
            win32con.WS_POPUP,
            self.x,
            self.y,
            w,
            h,
            0,
            0,
            hinst,
            None,
        )
        _INSTANCES[self.hwnd] = self
        if self.visible:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)

    @staticmethod
    def _global_wnd_proc(hwnd, msg, wparam, lparam):
        try:
            inst = _INSTANCES.get(hwnd)
            if inst is not None:
                res = inst._handle_msg(hwnd, msg, wparam, lparam)
                if res is not None:
                    return res
        except Exception as e:
            print(f"[trans][Pill] WndProc 异常已拦截: {e}")
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _cur_size(self) -> tuple[int, int]:
        return (self.COL_W, self.COL_H) if self.collapsed else (self.EXP_W, self.EXP_H)

    def set_mode(self, mode: str) -> None:
        if mode in ("en", "bi", "zh") and mode != self.mode:
            self.mode = mode
            self.redraw()

    def set_enabled(self, enabled: bool) -> None:
        val = bool(enabled)
        if val != self.enabled:
            self.enabled = val
            self.redraw()
            if self.hover_id == "power":
                self._update_tooltip_for_hover()

    def set_engine_state(self, state: str) -> None:
        if state != self.engine_state:
            self.engine_state = state
            self.redraw()

    def show(self) -> None:
        self.visible = True
        self.redraw()
        if self.hwnd:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNOACTIVATE)
            w, h = self._cur_size()
            win32gui.SetWindowPos(
                self.hwnd,
                win32con.HWND_TOPMOST,
                self.x,
                self.y,
                w,
                h,
                win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
            )

    def bring_to_top(self) -> None:
        """确保悬浮工具条在用户未隐藏时始终置顶于翻译覆盖层与其他窗口之上，绝不丢失"""
        if self.visible and self.hwnd:
            try:
                win32gui.SetWindowPos(
                    self.hwnd,
                    win32con.HWND_TOPMOST,
                    0,
                    0,
                    0,
                    0,
                    win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE | win32con.SWP_SHOWWINDOW,
                )
            except Exception:
                pass

    def hide(self) -> None:
        self.visible = False
        self._tooltip.hide()
        if self.hwnd:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)

    def set_collapsed(self, collapsed: bool) -> None:
        if collapsed == self.collapsed:
            return
        self._tooltip.hide()
        old_w, _ = self._cur_size()
        self.collapsed = collapsed
        new_w, _ = self._cur_size()
        self.x += (old_w - new_w)
        self.redraw()
        if self.on_position_changed:
            self.on_position_changed(self.x, self.y, self.collapsed)

    def _dot_color(self) -> tuple[int, int, int, int]:
        if not self.enabled:
            return (248, 113, 113, 255)  # 柔和红：总开关已关闭/暂停
        if self.engine_state == "busy":
            return (251, 191, 36, 255)  # 琥珀黄：翻译中
        if self.engine_state == "error":
            return (248, 113, 113, 255)  # 红：异常
        if self.mode == "en":
            return (148, 163, 184, 255)  # 灰：原界面
        if self.engine_state == "browser":
            return (16, 185, 129, 255)  # 翠绿：网页 DOM 联动
        return (56, 189, 248, 255)  # 天蓝：桌面实时翻译

    @staticmethod
    def _draw_centered_text(draw: ImageDraw.ImageDraw, box: tuple[float, float, float, float], text: str, font, fill) -> None:
        x1, y1, x2, y2 = box
        bbox = draw.textbbox((0, 0), text, font=font)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        tx = x1 + (x2 - x1 - tw) / 2 - bbox[0]
        ty = y1 + (y2 - y1 - th) / 2 - bbox[1]
        draw.text((tx, ty), text, font=font, fill=fill)

    @staticmethod
    def _draw_vector_icon(
        draw: ImageDraw.ImageDraw,
        kind: str,
        box: tuple[float, float, float, float],
        col: tuple[int, int, int, int],
        stroke: int,
    ) -> None:
        """手绘高清晰 2x 抗锯齿矢量图标，彻底告别字体缺字/符号雷同问题"""
        x1, y1, x2, y2 = box
        cx = (x1 + x2) / 2.0
        cy = (y1 + y2) / 2.0
        r = min(x2 - x1, y2 - y1) * 0.29

        if kind == "power":
            # 0. 总开关电源图标 ⏻：顶部开口圆弧 + 顶部竖线
            draw.arc(
                (cx - r * 0.92, cy - r * 0.92, cx + r * 0.92, cy + r * 0.92),
                start=-55,
                end=235,
                fill=col,
                width=stroke,
            )
            draw.line((cx, cy - r * 1.10, cx, cy - r * 0.15), fill=col, width=stroke)
            return

        if kind == "refresh":
            # 1. 刷新重译：280° 圆弧 + 箭头
            draw.arc(
                (cx - r, cy - r, cx + r, cy + r),
                start=35,
                end=325,
                fill=col,
                width=stroke,
            )
            # 在 325° 处画实心三角形箭头
            ang = math.radians(325)
            ax = cx + r * math.cos(ang)
            ay = cy + r * math.sin(ang)
            a_sz = r * 0.48
            draw.polygon(
                [
                    (ax + a_sz * 0.35, ay + a_sz * 0.55),
                    (ax + a_sz * 0.55, ay - a_sz * 0.75),
                    (ax - a_sz * 0.78, ay - a_sz * 0.15),
                ],
                fill=col,
            )

        elif kind == "settings":
            # 2. 设置：8 齿机械齿轮 + 中心圆孔
            outer_r = r * 1.08
            inner_r = r * 0.68
            hole_r = r * 0.32
            for i in range(8):
                ang = math.radians(i * 45)
                tx1 = cx + inner_r * 0.85 * math.cos(ang)
                ty1 = cy + inner_r * 0.85 * math.sin(ang)
                tx2 = cx + outer_r * math.cos(ang)
                ty2 = cy + outer_r * math.sin(ang)
                draw.line((tx1, ty1, tx2, ty2), fill=col, width=max(stroke + 1, int(r * 0.36)))
            draw.ellipse(
                (cx - inner_r, cy - inner_r, cx + inner_r, cy + inner_r),
                outline=col,
                width=max(stroke, int(r * 0.30)),
            )
            draw.ellipse(
                (cx - hole_r, cy - hole_r, cx + hole_r, cy + hole_r),
                fill=(15, 23, 42, 246),
            )

        elif kind == "hide":
            # 3. 隐藏到任务栏托盘：向下箭头 + 底部托盘托槽 [ ↓ ]
            top_y = cy - r * 0.92
            tip_y = cy + r * 0.30
            tray_y = cy + r * 0.85
            draw.line((cx, top_y, cx, tip_y), fill=col, width=stroke)
            aw = r * 0.56
            draw.line((cx - aw, tip_y - aw * 0.72, cx, tip_y), fill=col, width=stroke)
            draw.line((cx + aw, tip_y - aw * 0.72, cx, tip_y), fill=col, width=stroke)
            tw = r * 0.92
            th = r * 0.36
            draw.line((cx - tw, tray_y - th, cx - tw, tray_y), fill=col, width=stroke)
            draw.line((cx - tw, tray_y, cx + tw, tray_y), fill=col, width=stroke)
            draw.line((cx + tw, tray_y - th, cx + tw, tray_y), fill=col, width=stroke)

    def redraw(self) -> None:
        if not self.hwnd:
            return
        w, h = self._cur_size()
        S = 2  # 2x 超采样抗锯齿
        img = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        self._hit_boxes = []

        def sc(logical_val: float) -> float:
            return logical_val * self.dpi * S

        if self.collapsed:
            m = sc(4)
            draw.ellipse(
                (m, m + sc(2), w * S - m, h * S - m + sc(2)),
                fill=(2, 6, 23, 95),
            )
            bg = (30, 41, 59, 248) if self.hover_id == "orb" else (15, 23, 42, 242)
            draw.ellipse(
                (m, m, w * S - m, h * S - m),
                fill=bg,
                outline=self._dot_color(),
                width=max(2, int(sc(2.5))),
            )
            label = {"en": "EN", "bi": "双", "zh": "中"}[self.mode]
            font_orb = self._font(17, bold=True, oversample=S)
            self._draw_centered_text(draw, (m, m, w * S - m, h * S - m), label, font_orb, (248, 250, 252, 255))
            self._hit_boxes.append(("orb", (self._s(4), self._s(4), w - self._s(4), h - self._s(4))))
        else:
            pad = 3
            radius = sc(26)
            # 外阴影
            draw.rounded_rectangle(
                (sc(pad), sc(pad + 2), sc(self.BASE_EXP_W - pad), sc(self.BASE_EXP_H - pad + 1)),
                radius=radius,
                fill=(2, 6, 23, 95),
            )
            # 厚实胶囊主体（关闭/暂停时边框变暗灰以示待机）
            pill_bg = (15, 23, 42, 246) if self.enabled else (30, 41, 59, 230)
            pill_outline = (100, 116, 139, 200) if self.enabled else (148, 163, 184, 150)
            draw.rounded_rectangle(
                (sc(pad), sc(pad), sc(self.BASE_EXP_W - pad), sc(self.BASE_EXP_H - pad)),
                radius=radius,
                fill=pill_bg,
                outline=pill_outline,
                width=max(2, int(sc(1.4))),
            )

            stroke_w = max(2, int(round(1.9 * self.dpi * S)))

            # 左侧：可点击总开关电源键 ⏻（点一下随时关闭/开启）
            pwr_box_l = (12, 11, 44, self.BASE_EXP_H - 11)
            self._hit_boxes.append(("power", (self._s(pwr_box_l[0]), self._s(pwr_box_l[1]), self._s(pwr_box_l[2]), self._s(pwr_box_l[3]))))
            pwr_box_s = (sc(pwr_box_l[0]), sc(pwr_box_l[1]), sc(pwr_box_l[2]), sc(pwr_box_l[3]))
            if self.hover_id == "power":
                draw.rounded_rectangle(pwr_box_s, radius=sc(15), fill=(51, 65, 85, 240))
            elif not self.enabled:
                draw.rounded_rectangle(pwr_box_s, radius=sc(15), fill=(127, 29, 29, 130))
            self._draw_vector_icon(draw, "power", pwr_box_s, self._dot_color(), stroke_w)

            # 三态主按钮槽
            draw.rounded_rectangle(
                (sc(50), sc(9), sc(270), sc(self.BASE_EXP_H - 9)),
                radius=sc(20),
                fill=(30, 41, 59, 242) if self.enabled else (15, 23, 42, 190),
            )

            segments = [
                ("en", "EN", (54, 12, 120, self.BASE_EXP_H - 12)),
                ("bi", "双语", (123, 12, 199, self.BASE_EXP_H - 12)),
                ("zh", "中", (202, 12, 266, self.BASE_EXP_H - 12)),
            ]
            font_btn = self._font(15, bold=True, oversample=S)
            for sid, text, (lx1, ly1, lx2, ly2) in segments:
                self._hit_boxes.append((sid, (self._s(lx1), self._s(ly1), self._s(lx2), self._s(ly2))))
                active = self.enabled and (self.mode == sid)
                hovered = self.hover_id == sid
                box_s = (sc(lx1), sc(ly1), sc(lx2), sc(ly2))
                if active:
                    fill_col = (37, 99, 235, 255) if sid != "en" else (71, 85, 105, 255)
                    draw.rounded_rectangle(box_s, radius=sc(17), fill=fill_col)
                    txt_col = (255, 255, 255, 255)
                elif hovered:
                    draw.rounded_rectangle(box_s, radius=sc(17), fill=(51, 65, 85, 235))
                    txt_col = (248, 250, 252, 255)
                else:
                    txt_col = (186, 198, 214, 255) if self.enabled else (100, 116, 139, 220)
                self._draw_centered_text(draw, box_s, text, font_btn, txt_col)

            # 右侧清晰分隔线
            draw.line(
                (sc(279), sc(16), sc(279), sc(self.BASE_EXP_H - 16)),
                fill=(71, 85, 105, 175),
                width=max(1, int(sc(1))),
            )

            # 右侧 3 个无重复清晰矢量图标：刷新 / 设置 / 隐藏到托盘
            icons = [
                ("refresh", (286, 11, 317, self.BASE_EXP_H - 11), (56, 189, 248, 255)),
                ("settings", (319, 11, 350, self.BASE_EXP_H - 11), (167, 139, 250, 255)),
                ("hide", (352, 11, 383, self.BASE_EXP_H - 11), (248, 113, 113, 255)),
            ]
            for iid, (lx1, ly1, lx2, ly2), hover_tint in icons:
                self._hit_boxes.append((iid, (self._s(lx1), self._s(ly1), self._s(lx2), self._s(ly2))))
                box_s = (sc(lx1), sc(ly1), sc(lx2), sc(ly2))
                if self.hover_id == iid:
                    draw.rounded_rectangle(box_s, radius=sc(14), fill=(51, 65, 85, 240))
                    col = hover_tint
                else:
                    col = (203, 213, 225, 255)
                self._draw_vector_icon(draw, iid, box_s, col, stroke_w)

        final_img = img.resize((w, h), Image.Resampling.LANCZOS)
        push_rgba_to_layered_window(self.hwnd, final_img, self.x, self.y)

    def _tooltip_text_for(self, hit_id: str) -> str:
        if hit_id == "power":
            if not self.enabled:
                return "总开关（已关闭）：点击或按 Alt+P 立即重新开启翻译"
            if self.engine_state == "busy":
                return "总开关（已开启 · 翻译中）：点击或按 Alt+P 随时暂停关闭"
            if self.engine_state == "browser":
                return "总开关（已开启 · 浏览器联动）：点击或按 Alt+P 随时关闭"
            if self.mode == "en":
                return "总开关（已开启 · 原文待机）：点击或按 Alt+P 随时关闭"
            return "总开关（已开启 · 实时翻译中）：点击或按 Alt+P 随时关闭"
        tips = {
            "en": "EN 原文：关闭译文显示，保留原始界面 (快捷键 Alt+T)",
            "bi": "双语伴读：右侧清爽对照中英文，不遮挡原界面 (Alt+T)",
            "zh": "纯中文：原地替换为中文（按住 Alt 键临时透视原英文）",
            "refresh": "刷新重译：立即重新扫描并翻译当前窗口 (快捷键 Alt+R)",
            "settings": "设置：添加/切换大模型 API、免费引擎与开机自启",
            "hide": "隐藏到托盘：收进任务栏右下角（点「译」图标或按 Alt+H 找回）",
        }
        return tips.get(hit_id, "")

    def _update_tooltip_for_hover(self) -> None:
        if not self.visible or self._dragging or not self.hover_id:
            self._tooltip.hide()
            return
        tip = self._tooltip_text_for(self.hover_id)
        if not tip:
            self._tooltip.hide()
            return
        # 锚定在当前悬停按钮的正下方居中位置
        anchor_cx = self.x + self._cur_size()[0] // 2
        for hid, (x1, _y1, x2, _y2) in self._hit_boxes:
            if hid == self.hover_id:
                anchor_cx = self.x + (x1 + x2) // 2
                break
        _, cur_h = self._cur_size()
        self._tooltip.show_at(tip, anchor_cx, self.y, self.y + cur_h)

    def _hit_test(self, px: int, py: int) -> str | None:
        for hid, (x1, y1, x2, y2) in self._hit_boxes:
            if x1 <= px <= x2 and y1 <= py <= y2:
                return hid
        return None

    def _show_context_menu(self) -> None:
        menu = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(
            menu,
            win32con.MF_STRING,
            CMD_TOGGLE_ENABLED,
            "关闭 / 暂停翻译 (Alt+P)" if self.enabled else "开启翻译 (Alt+P)",
        )
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING | (win32con.MF_CHECKED if self.enabled and self.mode == "en" else 0), CMD_MODE_EN, "EN  原文")
        win32gui.AppendMenu(menu, win32con.MF_STRING | (win32con.MF_CHECKED if self.enabled and self.mode == "bi" else 0), CMD_MODE_BI, "双语  伴读对照")
        win32gui.AppendMenu(menu, win32con.MF_STRING | (win32con.MF_CHECKED if self.enabled and self.mode == "zh" else 0), CMD_MODE_ZH, "中  纯中文汉化")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_REFRESH, "立即刷新重译 (Alt+R)")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_SNIP, "截图框选查词 (F2)")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_HIDE, "隐藏悬浮按钮到任务栏托盘 (Alt+H)")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_SETTINGS, "设置 · 添加 / 管理 API 与免费引擎")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, CMD_QUIT, "退出 trans")

        cx, cy = win32api.GetCursorPos()
        cmd = win32gui.TrackPopupMenu(
            menu,
            win32con.TPM_LEFTALIGN | win32con.TPM_RIGHTBUTTON | win32con.TPM_RETURNCMD,
            cx,
            cy,
            0,
            self.hwnd,
            None,
        )
        win32gui.DestroyMenu(menu)
        if cmd == CMD_TOGGLE_ENABLED and self.on_toggle_enabled:
            self.on_toggle_enabled()
        elif cmd == CMD_MODE_EN and self.on_mode_select:
            self.on_mode_select("en")
        elif cmd == CMD_MODE_BI and self.on_mode_select:
            self.on_mode_select("bi")
        elif cmd == CMD_MODE_ZH and self.on_mode_select:
            self.on_mode_select("zh")
        elif cmd == CMD_REFRESH and self.on_refresh:
            self.on_refresh()
        elif cmd == CMD_SNIP and self.on_snip:
            self.on_snip()
        elif cmd == CMD_HIDE and self.on_hide:
            self.on_hide()
        elif cmd == CMD_SETTINGS and self.on_settings:
            self.on_settings()
        elif cmd == CMD_QUIT and self.on_quit:
            self.on_quit()

    def _handle_msg(self, hwnd, msg, wparam, lparam):
        if msg == WM_MOUSEACTIVATE:
            return MA_NOACTIVATE

        if msg == WM_LBUTTONDOWN:
            self._tooltip.hide()
            self._dragging = True
            self._drag_moved = False
            px = ctypes.c_short(lparam & 0xFFFF).value
            py = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            try:
                self._drag_start_cursor = win32api.GetCursorPos()
            except Exception:
                self._drag_start_cursor = (self.x + px, self.y + py)
            self._drag_start_win = (self.x, self.y)
            win32gui.SetCapture(hwnd)
            return 0

        if msg == WM_MOUSEMOVE:
            if self._dragging:
                px = ctypes.c_short(lparam & 0xFFFF).value
                py = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                try:
                    cx, cy = win32api.GetCursorPos()
                except Exception:
                    cx, cy = self.x + px, self.y + py
                dx = cx - self._drag_start_cursor[0]
                dy = cy - self._drag_start_cursor[1]
                if abs(dx) > 4 or abs(dy) > 4:
                    self._drag_moved = True
                if self._drag_moved:
                    self.x = self._drag_start_win[0] + dx
                    self.y = self._drag_start_win[1] + dy
                    # 硬件级零开销移动，拖拽期间绝不重新渲染 Pillow 图像，彻底消除卡顿！
                    win32gui.SetWindowPos(
                        hwnd,
                        win32con.HWND_TOPMOST,
                        self.x,
                        self.y,
                        0,
                        0,
                        win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
                    )
                return 0

            if not self._tracking_leave:
                tme = TRACKMOUSEEVENT(ctypes.sizeof(TRACKMOUSEEVENT), 0x00000002, hwnd, 0)
                _user32.TrackMouseEvent(ctypes.byref(tme))
                self._tracking_leave = True

            px = ctypes.c_short(lparam & 0xFFFF).value
            py = ctypes.c_short((lparam >> 16) & 0xFFFF).value
            hit = self._hit_test(px, py)
            if hit != self.hover_id:
                self.hover_id = hit
                self.redraw()
                self._update_tooltip_for_hover()
            return 0

        if msg == WM_MOUSELEAVE:
            self._tracking_leave = False
            self._tooltip.hide()
            if self.hover_id is not None:
                self.hover_id = None
                self.redraw()
            return 0

        if msg == WM_LBUTTONUP:
            if self._dragging:
                self._dragging = False
                try:
                    win32gui.ReleaseCapture()
                except Exception:
                    pass
                if self._drag_moved:
                    if self.on_position_changed:
                        self.on_position_changed(self.x, self.y, self.collapsed)
                    return 0

                px = ctypes.c_short(lparam & 0xFFFF).value
                py = ctypes.c_short((lparam >> 16) & 0xFFFF).value
                hit = self._hit_test(px, py)
                if hit == "power" and self.on_toggle_enabled:
                    self.on_toggle_enabled()
                elif hit in ("en", "bi", "zh") and self.on_mode_select:
                    self.on_mode_select(hit)
                elif hit == "refresh" and self.on_refresh:
                    self.on_refresh()
                elif hit == "settings" and self.on_settings:
                    self.on_settings()
                elif hit == "hide" and self.on_hide:
                    self.on_hide()
                elif hit == "orb":
                    self.set_collapsed(False)
            return 0

        if msg == WM_RBUTTONUP:
            self._tooltip.hide()
            self._show_context_menu()
            return 0

        return None

    def destroy(self) -> None:
        self._tooltip.destroy()
        if self.hwnd:
            _INSTANCES.pop(self.hwnd, None)
            try:
                win32gui.DestroyWindow(self.hwnd)
            except Exception:
                pass
            self.hwnd = 0


_INSTANCES: dict[int, FloatingPillBar] = {}
