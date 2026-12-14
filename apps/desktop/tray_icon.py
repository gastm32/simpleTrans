"""
Windows 原生任务栏系统托盘图标（无需额外第三方依赖，纯 pywin32 + Pillow）
- 运行时常驻 Windows 右下角任务栏托盘区（与微信/GitHub/ChatGPT 图标同列）
- 左键单击托盘图标：立即显示 / 隐藏悬浮主控胶囊
- 右键托盘图标：完整快捷菜单（显示/隐藏、切换 EN / 双语 / 中、刷新、截图查词、管理 API 设置、退出）
- 自动响应 explorer.exe 重启后的 TaskbarCreated 消息，图标不丢失
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

import win32api
import win32con
import win32gui
from PIL import Image, ImageDraw, ImageFont

from config import get_app_data_dir


WM_TRAY_CALLBACK = win32con.WM_USER + 20

TRAY_CMD_TOGGLE_ENABLED = 2000
TRAY_CMD_TOGGLE_PILL = 2001
TRAY_CMD_MODE_EN = 2002
TRAY_CMD_MODE_BI = 2003
TRAY_CMD_MODE_ZH = 2004
TRAY_CMD_REFRESH = 2005
TRAY_CMD_SNIP = 2006
TRAY_CMD_SETTINGS = 2007
TRAY_CMD_QUIT = 2008


def _ensure_tray_ico() -> Path:
    """生成高清晰多分辨率系统托盘 .ico 图标（圆角蓝底 + 亮白「译」字）"""
    ico_path = get_app_data_dir() / "trans_tray.ico"
    size = 128
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # 现代渐变感深蓝圆角图标底板
    draw.rounded_rectangle((6, 6, size - 6, size - 6), radius=28, fill=(37, 99, 235, 255))
    draw.rounded_rectangle((10, 10, size - 10, size - 10), radius=24, outline=(147, 197, 253, 180), width=3)

    # 绘制居中粗体「译」字
    fonts_dir = r"C:\Windows\Fonts"
    font_path = next(
        (os.path.join(fonts_dir, n) for n in ("msyhbd.ttc", "msyh.ttc", "simhei.ttf") if os.path.exists(os.path.join(fonts_dir, n))),
        None,
    )
    font = ImageFont.truetype(font_path, 72) if font_path else ImageFont.load_default()
    glyph = "译"
    bbox = draw.textbbox((0, 0), glyph, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    tx = (size - tw) / 2 - bbox[0]
    ty = (size - th) / 2 - bbox[1] - 2
    draw.text((tx, ty), glyph, font=font, fill=(255, 255, 255, 255))

    # 右下角小绿点徽标，提升辨识度
    draw.ellipse((size - 34, size - 34, size - 12, size - 12), fill=(16, 185, 129, 255), outline=(255, 255, 255, 255), width=3)

    img.save(str(ico_path), format="ICO", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64)])
    return ico_path


class SystemTrayIcon:
    _class_registered = False
    _class_name = "TransTrayHostWindow"

    def __init__(
        self,
        get_mode: Callable[[], str],
        is_enabled: Callable[[], bool],
        is_pill_visible: Callable[[], bool],
        get_engine_label: Callable[[], str],
        on_toggle_enabled: Callable[[], None],
        on_toggle_pill: Callable[[], None],
        on_mode_select: Callable[[str], None],
        on_refresh: Callable[[], None],
        on_snip: Callable[[], None],
        on_settings: Callable[[], None],
        on_quit: Callable[[], None],
    ):
        self.get_mode = get_mode
        self.is_enabled = is_enabled
        self.is_pill_visible = is_pill_visible
        self.get_engine_label = get_engine_label
        self.on_toggle_enabled = on_toggle_enabled
        self.on_toggle_pill = on_toggle_pill
        self.on_mode_select = on_mode_select
        self.on_refresh = on_refresh
        self.on_snip = on_snip
        self.on_settings = on_settings
        self.on_quit = on_quit

        self._wm_taskbar_created = win32gui.RegisterWindowMessage("TaskbarCreated")
        self.hwnd: int = 0
        self.hicon: int = 0
        self._added: bool = False

        self._create_host_window()
        self._load_icon()
        self._add_icon()

    def _create_host_window(self) -> None:
        hinst = win32api.GetModuleHandle(None)
        if not SystemTrayIcon._class_registered:
            wc = win32gui.WNDCLASS()
            wc.lpfnWndProc = self._global_wnd_proc
            wc.hInstance = hinst
            wc.lpszClassName = self._class_name
            try:
                win32gui.RegisterClass(wc)
            except Exception:
                pass
            SystemTrayIcon._class_registered = True

        self.hwnd = win32gui.CreateWindow(
            self._class_name,
            "trans Tray",
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            hinst,
            None,
        )
        _TRAY_INSTANCES[self.hwnd] = self

    def _load_icon(self) -> None:
        try:
            ico_path = _ensure_tray_ico()
            self.hicon = win32gui.LoadImage(
                0,
                str(ico_path),
                win32con.IMAGE_ICON,
                0,
                0,
                win32con.LR_LOADFROMFILE | win32con.LR_DEFAULTSIZE,
            )
        except Exception:
            self.hicon = win32gui.LoadIcon(0, win32con.IDI_APPLICATION)

    def _build_tooltip(self) -> str:
        if not self.is_enabled():
            return "trans [已关闭/暂停] · 点击托盘或按 Alt+P 开启"
        mode_map = {"en": "EN 原文", "bi": "双语", "zh": "纯中文"}
        m = mode_map.get(self.get_mode(), "EN")
        eng = self.get_engine_label()
        tip = f"trans [{m}] · {eng}"
        return tip[:120]

    def _add_icon(self) -> None:
        if not self.hwnd:
            return
        flags = win32gui.NIF_ICON | win32gui.NIF_MESSAGE | win32gui.NIF_TIP
        nid = (self.hwnd, 1, flags, WM_TRAY_CALLBACK, self.hicon, self._build_tooltip())
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_ADD, nid)
            self._added = True
        except Exception as e:
            print(f"[trans] 托盘图标注册失败: {e}")

    def update_tooltip(self) -> None:
        if not self.hwnd or not self._added:
            return
        flags = win32gui.NIF_TIP | win32gui.NIF_ICON
        nid = (self.hwnd, 1, flags, WM_TRAY_CALLBACK, self.hicon, self._build_tooltip())
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
        except Exception:
            pass

    def show_balloon(self, title: str, text: str) -> None:
        if not self.hwnd or not self._added:
            return
        flags = win32gui.NIF_INFO
        nid = (
            self.hwnd,
            1,
            flags,
            WM_TRAY_CALLBACK,
            self.hicon,
            self._build_tooltip(),
            text[:250],
            2500,
            title[:60],
            win32gui.NIIF_INFO,
        )
        try:
            win32gui.Shell_NotifyIcon(win32gui.NIM_MODIFY, nid)
        except Exception:
            pass

    @staticmethod
    def _global_wnd_proc(hwnd, msg, wparam, lparam):
        try:
            inst = _TRAY_INSTANCES.get(hwnd)
            if inst is not None:
                res = inst._handle_msg(hwnd, msg, wparam, lparam)
                if res is not None:
                    return res
        except Exception as e:
            print(f"[trans][Tray] WndProc 异常已拦截: {e}")
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def _show_menu(self) -> None:
        menu = win32gui.CreatePopupMenu()
        enabled = self.is_enabled()
        vis = self.is_pill_visible()
        mode = self.get_mode()

        win32gui.AppendMenu(
            menu,
            win32con.MF_STRING,
            TRAY_CMD_TOGGLE_ENABLED,
            "关闭 / 暂停翻译 (Alt+P)" if enabled else "开启翻译 (Alt+P)",
        )
        win32gui.AppendMenu(
            menu,
            win32con.MF_STRING,
            TRAY_CMD_TOGGLE_PILL,
            "隐藏悬浮按钮 (Alt+H)" if vis else "显示悬浮按钮 (Alt+H)",
        )
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING | (win32con.MF_CHECKED if enabled and mode == "en" else 0), TRAY_CMD_MODE_EN, "EN  原文")
        win32gui.AppendMenu(menu, win32con.MF_STRING | (win32con.MF_CHECKED if enabled and mode == "bi" else 0), TRAY_CMD_MODE_BI, "双语  伴读对照")
        win32gui.AppendMenu(menu, win32con.MF_STRING | (win32con.MF_CHECKED if enabled and mode == "zh" else 0), TRAY_CMD_MODE_ZH, "中  纯中文汉化")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, TRAY_CMD_REFRESH, "立即刷新重译 (Alt+R)")
        win32gui.AppendMenu(menu, win32con.MF_STRING, TRAY_CMD_SNIP, "截图框选查词 (F2)")
        win32gui.AppendMenu(menu, win32con.MF_STRING, TRAY_CMD_SETTINGS, "设置 · 添加 / 管理 API")
        win32gui.AppendMenu(menu, win32con.MF_SEPARATOR, 0, "")
        win32gui.AppendMenu(menu, win32con.MF_STRING, TRAY_CMD_QUIT, "退出 trans")

        cx, cy = win32api.GetCursorPos()
        # 托盘右键菜单需要先设前景窗口才能在点外部时正常自动收起
        try:
            win32gui.SetForegroundWindow(self.hwnd)
        except Exception:
            pass
        cmd = win32gui.TrackPopupMenu(
            menu,
            win32con.TPM_LEFTALIGN | win32con.TPM_RIGHTBUTTON | win32con.TPM_RETURNCMD,
            cx,
            cy,
            0,
            self.hwnd,
            None,
        )
        win32gui.PostMessage(self.hwnd, win32con.WM_NULL, 0, 0)
        win32gui.DestroyMenu(menu)

        if cmd == TRAY_CMD_TOGGLE_ENABLED:
            self.on_toggle_enabled()
        elif cmd == TRAY_CMD_TOGGLE_PILL:
            self.on_toggle_pill()
        elif cmd == TRAY_CMD_MODE_EN:
            self.on_mode_select("en")
        elif cmd == TRAY_CMD_MODE_BI:
            self.on_mode_select("bi")
        elif cmd == TRAY_CMD_MODE_ZH:
            self.on_mode_select("zh")
        elif cmd == TRAY_CMD_REFRESH:
            self.on_refresh()
        elif cmd == TRAY_CMD_SNIP:
            self.on_snip()
        elif cmd == TRAY_CMD_SETTINGS:
            self.on_settings()
        elif cmd == TRAY_CMD_QUIT:
            self.on_quit()

    def _handle_msg(self, hwnd, msg, wparam, lparam):
        if msg == self._wm_taskbar_created:
            self._add_icon()
            return 0
        if msg == WM_TRAY_CALLBACK:
            if lparam == win32con.WM_LBUTTONUP:
                self.on_toggle_pill()
                return 0
            if lparam == win32con.WM_RBUTTONUP:
                self._show_menu()
                return 0
        return None

    def destroy(self) -> None:
        if self.hwnd:
            if self._added:
                try:
                    win32gui.Shell_NotifyIcon(win32gui.NIM_DELETE, (self.hwnd, 1))
                except Exception:
                    pass
                self._added = False
            _TRAY_INSTANCES.pop(self.hwnd, None)
            try:
                win32gui.DestroyWindow(self.hwnd)
            except Exception:
                pass
            self.hwnd = 0
        if self.hicon:
            try:
                win32gui.DestroyIcon(self.hicon)
            except Exception:
                pass
            self.hicon = 0


_TRAY_INSTANCES: dict[int, SystemTrayIcon] = {}
