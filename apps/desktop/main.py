"""
trans 桌面总控（实时控件文本树 UIA 优先 + 智能缓存 + OCR 自动兜底）
彻底升级为“针对软件里实时存在的文字直接翻译”的稳定架构：
1. 浏览器网页（已联动扩展）：原生 120fps DOM 三态切换。
2. 现代桌面软件（Electron / VS Code / Antigravity / Notion / Discord / Office / WinUI / WPF 等）：
   - 通过 Windows 原生 UIAutomation 实时读取窗口内所有可见文本控件与精确坐标（耗时 ~10ms），
   - 无需反复隐藏覆盖层或截死图！不管滚轮、触控板、拖滚动条、键盘翻页还是对话流式输出，
     已缓存文字 0ms 紧跟最新位置原地显示，新出现的英文异步翻译后无感补齐，零闪烁、零错字、零僵尸残留！
3. 不支持 UIA 的软件（游戏、扫描版 PDF、纯画布软件）：自动无缝切换为 100% 不透明防压行 OCR 覆盖层 + 右侧双语伴读栏。
4. 外部截图工具（微信/QQ/Snipaste/Win+Shift+S）唤起时自动冻结保持译文，完整截取带译文图片。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import faulthandler
import os
import queue
import sys
import threading
import time
import tkinter as tk
import traceback

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import win32api
import win32con
import win32gui
import win32process
from PIL import Image, ImageChops, ImageGrab

from bridge_server import LocalBridgeServer
from card import WordCard
from config import AppConfig, get_app_data_dir, load_config, save_config
from dict_engine import DictEngine
from llm_translator import KimiTranslator, needs_translation
from ocr_engine import TextBlock, WindowsOcr
from overlay import TranslationOverlay
from pill_bar import FloatingPillBar
from settings_dialog import SettingsDialog
from snipper import ScreenSnipper
from tray_icon import SystemTrayIcon
from uia_engine import UiaEngine


# Win32 常量
MOD_ALT = 0x0001
VK_F2 = 0x71
VK_T = 0x54
VK_R = 0x52
VK_H = 0x48
VK_P = 0x50
VK_MENU = 0x12

HOTKEY_SNIP = 101
HOTKEY_CYCLE_MODE = 102
HOTKEY_REFRESH = 103
HOTKEY_TOGGLE_HIDE = 104
HOTKEY_TOGGLE_ENABLED = 105

WH_MOUSE_LL = 14
WM_LBUTTONUP = 0x0202
WM_MOUSEWHEEL = 0x020A

DWMWA_EXTENDED_FRAME_BOUNDS = 9

BROWSER_PROCS = {
    "chrome.exe",
    "msedge.exe",
    "brave.exe",
    "arc.exe",
    "vivaldi.exe",
    "opera.exe",
    "firefox.exe",
}

SCREENSHOT_PROCS = {
    "screenclippinghost.exe",
    "snippingtool.exe",
    "snipaste.exe",
    "pixpin.exe",
    "sharex.exe",
    "fscapture.exe",
    "greenshot.exe",
    "flameshot.exe",
    "qqscreenshot.exe",
    "wechatocr.exe",
}
SCREENSHOT_CLASS_KEYWORDS = (
    "screencapture",
    "snapshot",
    "snipping",
    "snipaste",
    "pixpin",
    "screenclipping",
)

IGNORED_WIN_CLASSES = {
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "NotifyIconOverflowWindow",
    "TopLevelWindowForOverflowXamlIsland",
    "Xaml_WindowedPopupClass",
    "Progman",
    "WorkerW",
    "TaskListThumbnailWnd",
    "Windows.UI.Core.CoreWindow",
    "MultitaskingViewFrame",
    "ForegroundStaging",
    "ApplicationManager_DesktopShellWindow",
}


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("pt", POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_void_p),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

_dwmapi = ctypes.windll.dwmapi
_user32 = ctypes.windll.user32
_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
_user32.SetWindowsHookExW.restype = wintypes.HHOOK
_user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
_user32.CallNextHookEx.restype = ctypes.c_ssize_t
_user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
_user32.UnhookWindowsHookEx.restype = wintypes.BOOL


def _setup_crash_logging() -> None:
    log_path = get_app_data_dir() / "crash.log"
    try:
        fh = open(log_path, "a", encoding="utf-8")
        faulthandler.enable(file=fh, all_threads=True)
    except Exception:
        pass

    def _log_exc(prefix: str, exc_type, exc_value, exc_tb):
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        text = f"\n[{ts}] {prefix}\n" + "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        try:
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(text)
        except Exception:
            pass

    sys.excepthook = lambda t, v, tb: _log_exc("UNCAUGHT MAIN", t, v, tb)
    threading.excepthook = lambda args: _log_exc(
        f"UNCAUGHT THREAD {args.thread}", args.exc_type, args.exc_value, args.exc_traceback
    )


def _replace_existing_instance() -> None:
    """自动结束旧版 trans 进程并登记当前 PID，确保双击启动永远运行最新代码"""
    pid_file = get_app_data_dir() / "trans.pid"
    my_pid = os.getpid()
    if pid_file.exists():
        try:
            old_pid = int(pid_file.read_text(encoding="utf-8").strip())
            if old_pid and old_pid != my_pid:
                hproc = win32api.OpenProcess(
                    win32con.PROCESS_QUERY_LIMITED_INFORMATION | win32con.PROCESS_TERMINATE,
                    False,
                    old_pid,
                )
                try:
                    exe = os.path.basename(win32process.GetModuleFileNameEx(hproc, 0)).lower()
                    if exe in ("python.exe", "pythonw.exe", "trans.exe"):
                        win32api.TerminateProcess(hproc, 0)
                        time.sleep(0.25)
                finally:
                    win32api.CloseHandle(hproc)
        except Exception:
            pass
    try:
        pid_file.write_text(str(my_pid), encoding="utf-8")
    except Exception:
        pass


def _cleanup_pid_file() -> None:
    pid_file = get_app_data_dir() / "trans.pid"
    try:
        if pid_file.exists() and pid_file.read_text(encoding="utf-8").strip() == str(os.getpid()):
            pid_file.unlink(missing_ok=True)
    except Exception:
        pass


def get_window_visual_rect(hwnd: int) -> tuple[int, int, int, int] | None:
    if not hwnd or not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
        return None
    if win32gui.IsIconic(hwnd):
        return None
    r = RECT()
    try:
        hr = _dwmapi.DwmGetWindowAttribute(
            wintypes.HWND(hwnd),
            wintypes.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS),
            ctypes.byref(r),
            ctypes.sizeof(r),
        )
        if hr == 0 and r.right > r.left + 60 and r.bottom > r.top + 60:
            return (int(r.left), int(r.top), int(r.right), int(r.bottom))
    except Exception:
        pass
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        if right > left + 60 and bottom > top + 60:
            return (int(left), int(top), int(right), int(bottom))
    except Exception:
        pass
    return None


def get_window_class(hwnd: int) -> str:
    try:
        return win32gui.GetClassName(hwnd) or ""
    except Exception:
        return ""


def get_process_name(hwnd: int) -> str:
    try:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        if not pid:
            return ""
        hproc = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        try:
            exe = win32process.GetModuleFileNameEx(hproc, 0)
            return os.path.basename(exe).lower()
        finally:
            win32api.CloseHandle(hproc)
    except Exception:
        return ""


def get_window_title(hwnd: int) -> str:
    try:
        return win32gui.GetWindowText(hwnd) or ""
    except Exception:
        return ""


def grab_rect_safe(rect: tuple[int, int, int, int]) -> Image.Image | None:
    try:
        return ImageGrab.grab(bbox=rect, all_screens=True)
    except Exception:
        try:
            return ImageGrab.grab(bbox=rect)
        except Exception:
            return None


def make_thumbnail_sig(img: Image.Image) -> Image.Image:
    return img.convert("L").resize((64, 36), Image.Resampling.BILINEAR)


def thumb_diff_score(a: Image.Image | None, b: Image.Image | None) -> float:
    if a is None or b is None:
        return 999.0
    diff = ImageChops.difference(a, b)
    hist = diff.histogram()
    total = sum(hist)
    if total <= 0:
        return 0.0
    weighted = sum(i * c for i, c in enumerate(hist))
    return weighted / total


class WindowThemePalette:
    """一次性采样窗口左栏/主区背景与明暗主题，供 UIA 实时渲染复用，彻底告别反复隐藏截屏闪烁"""

    def __init__(self, img: Image.Image | None = None):
        self.win_w = 1200
        self.side_bg = (246, 247, 250)
        self.main_bg = (255, 255, 255)
        self.side_fg = (30, 41, 59)
        self.main_fg = (15, 23, 42)
        self.is_dark = False
        if img is not None:
            self._analyze(img)

    @staticmethod
    def _median_rgb(samples: list[tuple[int, int, int]]) -> tuple[int, int, int]:
        if not samples:
            return (255, 255, 255)
        m = len(samples) // 2
        return (
            sorted(c[0] for c in samples)[m],
            sorted(c[1] for c in samples)[m],
            sorted(c[2] for c in samples)[m],
        )

    def _analyze(self, img: Image.Image) -> None:
        rgb = img.convert("RGB")
        w, h = rgb.size
        self.win_w = max(1, w)
        px = rgb.load()
        side_pts: list[tuple[int, int, int]] = []
        main_pts: list[tuple[int, int, int]] = []
        side_x_max = max(10, int(w * 0.24))
        for y in range(max(10, int(h * 0.12)), max(20, int(h * 0.88)), max(12, h // 18)):
            for x in range(10, side_x_max, max(12, side_x_max // 8)):
                side_pts.append(px[x, y])
            for x in range(int(w * 0.32), max(int(w * 0.35), int(w * 0.92)), max(24, w // 16)):
                main_pts.append(px[x, y])

        self.side_bg = self._median_rgb(side_pts)
        self.main_bg = self._median_rgb(main_pts)
        main_lum = 0.299 * self.main_bg[0] + 0.587 * self.main_bg[1] + 0.114 * self.main_bg[2]
        side_lum = 0.299 * self.side_bg[0] + 0.587 * self.side_bg[1] + 0.114 * self.side_bg[2]
        self.is_dark = main_lum < 132
        self.main_fg = (241, 245, 249) if main_lum < 132 else (15, 23, 42)
        self.side_fg = (226, 232, 240) if side_lum < 132 else (30, 41, 59)

    def sample(self, x1: int, y1: int, x2: int, y2: int) -> tuple[tuple[int, int, int], tuple[int, int, int], bool]:
        if x1 < self.win_w * 0.25 and x2 < self.win_w * 0.34:
            lum = 0.299 * self.side_bg[0] + 0.587 * self.side_bg[1] + 0.114 * self.side_bg[2]
            return self.side_bg, self.side_fg, lum < 132
        return self.main_bg, self.main_fg, self.is_dark


class TransDesktopApp:
    def __init__(self):
        self.cfg: AppConfig = load_config()
        self.enabled: bool = bool(self.cfg.enabled)
        self.mode: str = self.cfg.mode if self.cfg.mode in ("en", "bi", "zh") else "en"
        self._own_pid = os.getpid()
        self._shutting_down = False

        # 隐藏的 Tkinter 根窗口 + 纯 Python 无锁事件队列
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.report_callback_exception = self._on_tk_exception
        self._ui_queue: queue.SimpleQueue = queue.SimpleQueue()

        # 受控后台线程池：UIA 实时扫描线程 + 翻译 API 线程 + OCR 兜底线程，互不阻塞
        self._uia_poll_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trans-UiaPoll")
        self._api_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trans-ApiBatch")
        self._ocr_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trans-OcrFallback")
        self._mouse_hook_handle = None
        self._mouse_hook_proc = None

        # 核心引擎：UIA 实时控件树优先 + OCR 兜底
        self.uia = UiaEngine()
        self.ocr = WindowsOcr()
        self.dict_engine = DictEngine()
        self.translator = KimiTranslator(self.cfg)

        # 内存级零延迟翻译热缓存（叠加 SQLite 磁盘缓存）+ 正在请求中的去重集合
        self._mem_cache: dict[str, str] = {}
        self._inflight_texts: set[str] = set()
        self._cache_lock = threading.Lock()

        # 窗口级状态记录
        self._window_themes: dict[int, WindowThemePalette] = {}
        self._uia_support: dict[int, str] = {}  # hwnd -> "uia" | "ocr" | "probe1"
        self._uia_poll_busy: bool = False
        self._last_uia_poll_at: float = 0.0
        self._last_uia_layout_sig = None

        # F2 截图查词卡片 + 丝滑框选
        self.card = WordCard(self.root)
        self.card.withdraw()
        self.snipper = ScreenSnipper(self.root, self.on_snipped, self._on_snip_cancel)
        self._settings_win: SettingsDialog | None = None

        # Win32 透明鼠标穿透覆盖层
        self.overlay = TranslationOverlay()

        # 本地桥接服务（与浏览器插件双向联动）
        self.bridge = LocalBridgeServer(
            translator=self.translator,
            ws_port=self.cfg.ws_port,
            http_port=self.cfg.http_port,
            on_extension_mode=lambda m: self._post_ui(lambda: self._on_extension_mode_sync(m)),
            on_extension_status_change=lambda: self._post_ui(self._on_bridge_status_changed),
        )
        self.bridge.set_current_mode(self.mode)
        self.bridge.start()

        # 唯一悬浮三态主控胶囊按钮（每次启动默认显示；左侧电源键支持随时关闭/开启）
        self.pill = FloatingPillBar(
            initial_mode=self.mode,
            enabled=self.enabled,
            x=self.cfg.pill_x,
            y=self.cfg.pill_y,
            collapsed=False,
            hidden=False,
            on_toggle_enabled=lambda: self._post_ui(self.toggle_enabled),
            on_mode_select=lambda m: self._post_ui(lambda: self.set_mode(m, from_user=True)),
            on_refresh=lambda: self._post_ui(self.force_refresh),
            on_snip=lambda: self._post_ui(self.trigger_snip),
            on_hide=lambda: self._post_ui(self.hide_pill),
            on_settings=lambda: self._post_ui(self.open_settings),
            on_quit=lambda: self._post_ui(self.quit_app),
            on_position_changed=self._on_pill_moved,
        )

        # Windows 任务栏系统托盘图标
        self.tray = SystemTrayIcon(
            get_mode=lambda: self.mode,
            is_enabled=lambda: self.enabled,
            is_pill_visible=lambda: self.pill.visible,
            get_engine_label=lambda: self.cfg.active_engine_label(),
            on_toggle_enabled=lambda: self._post_ui(self.toggle_enabled),
            on_toggle_pill=lambda: self._post_ui(self.toggle_pill_visibility),
            on_mode_select=lambda m: self._post_ui(lambda: self.set_mode(m, from_user=True)),
            on_refresh=lambda: self._post_ui(self.force_refresh),
            on_snip=lambda: self._post_ui(self.trigger_snip),
            on_settings=lambda: self._post_ui(self.open_settings),
            on_quit=lambda: self._post_ui(self.quit_app),
        )

        # 活动窗口与渲染状态
        self._active_hwnd: int = 0
        self._active_proc: str = ""
        self._active_rect: tuple[int, int, int, int] | None = None
        self._rendered_hwnd: int = 0
        self._rendered_rect: tuple[int, int, int, int] | None = None
        self._rendered_blocks: list[TextBlock] = []
        self._rendered_mode: str = "en"
        self._rendered_sig: Image.Image | None = None

        self._scroll_settle_at: float = 0.0
        self._click_settle_at: float = 0.0
        self._pending_change_since: float = 0.0
        self._alt_peeking: bool = False
        self._screenshot_tool_active: bool = False
        self._job_seq: int = 0
        self._ocr_busy: bool = False

        self._start_global_hotkeys()
        self._start_mouse_hook()
        self.root.after(20, self._drain_ui_queue)
        self.root.after(110, self._tick_loop)

        if self.enabled and self.mode != "en":
            self.root.after(500, lambda: self.set_mode(self.mode, from_user=False))

    def _post_ui(self, fn) -> None:
        if self._shutting_down:
            return
        try:
            self._ui_queue.put_nowait(fn)
        except Exception:
            pass

    def _drain_ui_queue(self) -> None:
        if self._shutting_down:
            return
        for _ in range(64):
            try:
                fn = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn()
            except Exception as e:
                print(f"[trans] UI 队列回调异常: {e}")
        if not self._shutting_down:
            self.root.after(20, self._drain_ui_queue)

    def _on_tk_exception(self, exc, val, tb) -> None:
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        msg = f"\n[{ts}] TK CALLBACK EXCEPTION\n" + "".join(traceback.format_exception(exc, val, tb))
        try:
            with open(get_app_data_dir() / "crash.log", "a", encoding="utf-8") as f:
                f.write(msg)
        except Exception:
            pass
        print(msg)

    # ---------- 窗口判定 ----------

    def _is_screenshot_tool(self, hwnd: int) -> bool:
        if not hwnd:
            return False
        proc = get_process_name(hwnd)
        if proc in SCREENSHOT_PROCS:
            return True
        cls = get_window_class(hwnd).lower()
        if any(k in cls for k in SCREENSHOT_CLASS_KEYWORDS):
            return True
        title = get_window_title(hwnd).lower()
        if any(k in title for k in ("snipping tool", "截图工具", "snipaste", "pixpin")):
            return True
        return False

    def _is_ignored_window(self, hwnd: int) -> bool:
        if not hwnd:
            return True
        if hwnd in (self.overlay.hwnd, self.pill.hwnd, self.tray.hwnd, self.pill._tooltip.hwnd):
            return True
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == self._own_pid:
                return True
        except Exception:
            return True
        cls = get_window_class(hwnd)
        if cls in IGNORED_WIN_CLASSES:
            return True
        return False

    def _is_browser_dom_target(self, proc_name: str) -> bool:
        return proc_name in BROWSER_PROCS and self.bridge.browser_dom_ready

    # ---------- 总开关（随时关闭 / 开启）与模式切换 ----------

    def set_enabled(self, enabled: bool, from_user: bool = True) -> None:
        val = bool(enabled)
        self.enabled = val
        self.cfg.enabled = val

        if not val:
            if self.mode in ("bi", "zh"):
                self.cfg.last_active_mode = self.mode
            self._job_seq += 1
            self._ocr_busy = False
            self._scroll_settle_at = 0.0
            self._click_settle_at = 0.0
            self._last_uia_layout_sig = None
            self.overlay.hide()
            self.pill.set_enabled(False)
            self.pill.set_engine_state("idle")
            self.tray.update_tooltip()
            self.bridge.broadcast_mode("en")
            if from_user:
                try:
                    save_config(self.cfg)
                except Exception:
                    pass
            return

        # 重新开启：如果当前在 EN，自动恢复上次使用的中文/双语模式
        self.pill.set_enabled(True)
        target_mode = self.mode if self.mode in ("bi", "zh") else (self.cfg.last_active_mode if self.cfg.last_active_mode in ("bi", "zh") else "zh")
        self.set_mode(target_mode, from_user=from_user)

    def toggle_enabled(self) -> None:
        self.set_enabled(not self.enabled, from_user=True)

    def set_mode(self, mode: str, from_user: bool = True, force_refresh: bool = False) -> None:
        if mode not in ("en", "bi", "zh"):
            return
        # 如果当前处于总开关关闭状态，用户直接点 EN/双语/中 时自动重新开启
        if not self.enabled and from_user:
            self.enabled = True
            self.cfg.enabled = True
            self.pill.set_enabled(True)
        prev_mode = self.mode
        self.mode = mode
        self.cfg.mode = mode
        if mode in ("bi", "zh"):
            self.cfg.last_active_mode = mode
        self._scroll_settle_at = 0.0
        self._click_settle_at = 0.0
        self._last_uia_layout_sig = None

        if force_refresh:
            self._window_themes.clear()
            self._uia_support.clear()

        if from_user:
            try:
                save_config(self.cfg)
            except Exception:
                pass

        self.pill.set_mode(mode)
        self.tray.update_tooltip()
        self.bridge.broadcast_mode(mode, force_refresh=force_refresh)

        if mode == "en":
            self._job_seq += 1
            self._ocr_busy = False
            self.overlay.hide()
            self._rendered_mode = "en"
            self.pill.set_engine_state("idle")
            return

        self._refresh_active_window_info()
        if self._is_browser_dom_target(self._active_proc):
            self._job_seq += 1
            self._ocr_busy = False
            self.overlay.hide()
            self.pill.set_engine_state("browser")
            return

        # 同一窗口已有已翻译块时，双语 <-> 纯中文 0ms 瞬切
        if (
            not force_refresh
            and prev_mode != "en"
            and self._rendered_hwnd == self._active_hwnd
            and self._rendered_rect == self._active_rect
            and self._rendered_blocks
            and self._active_rect is not None
        ):
            self._rendered_mode = mode
            self.overlay.render_blocks(self._active_rect, self._rendered_blocks, mode, self.cfg.overlay_opacity)
            self.pill.bring_to_top()
            self.pill.set_engine_state("desktop")
            return

        # 立即触发一拍实时 UIA 探测/追踪（不支持 UIA 的窗口会自动落到 OCR）
        self._trigger_live_sync(force_ocr_loader=True)

    def cycle_mode(self) -> None:
        order = ["en", "bi", "zh"]
        nxt = order[(order.index(self.mode) + 1) % len(order)]
        self.set_mode(nxt, from_user=True)

    def force_refresh(self) -> None:
        if self.mode == "en":
            self.set_mode("bi", from_user=True, force_refresh=True)
            return
        self.set_mode(self.mode, from_user=False, force_refresh=True)

    def _on_extension_mode_sync(self, mode: str) -> None:
        if mode != self.mode:
            self.set_mode(mode, from_user=True)

    def _on_bridge_status_changed(self) -> None:
        if self.mode == "en":
            return
        self._refresh_active_window_info()
        if self._is_browser_dom_target(self._active_proc):
            self.overlay.hide()
            self.pill.set_engine_state("browser")
        elif self._active_hwnd:
            self.pill.set_engine_state("desktop")

    def hide_pill(self) -> None:
        if self.pill.visible:
            self.pill.hide()
            self.cfg.pill_hidden = True
            try:
                save_config(self.cfg)
            except Exception:
                pass
            self.tray.show_balloon(
                "trans 已最小化到托盘",
                "点击任务栏右下角「译」图标，或按 Alt+H 可随时重新显示悬浮按钮。",
            )

    def show_pill(self) -> None:
        if not self.pill.visible:
            self.pill.show()
            self.cfg.pill_hidden = False
            try:
                save_config(self.cfg)
            except Exception:
                pass

    def toggle_pill_visibility(self) -> None:
        if self.pill.visible:
            self.hide_pill()
        else:
            self.show_pill()

    def _on_pill_moved(self, x: int, y: int, collapsed: bool) -> None:
        self.cfg.pill_x = x
        self.cfg.pill_y = y
        self.cfg.pill_collapsed = collapsed
        try:
            save_config(self.cfg)
        except Exception:
            pass

    # ---------- 鼠标钩子（仅用于非 UIA 窗口的 OCR 兜底刷新；UIA 窗口直接靠实时控件树连续跟踪！） ----------

    def _start_mouse_hook(self) -> None:
        def _hook_loop():
            def _cb(nCode, wParam, lParam):
                try:
                    if nCode >= 0 and not self._shutting_down:
                        if wParam == WM_MOUSEWHEEL:
                            ms = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                            cx, cy = int(ms.pt.x), int(ms.pt.y)
                            self._post_ui(lambda x=cx, y=cy: self._on_mouse_wheel(x, y))
                        elif wParam == WM_LBUTTONUP:
                            ms = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                            cx, cy = int(ms.pt.x), int(ms.pt.y)
                            self._post_ui(lambda x=cx, y=cy: self._on_mouse_click(x, y))
                except Exception:
                    pass
                return _user32.CallNextHookEx(self._mouse_hook_handle, nCode, wParam, lParam)

            self._mouse_hook_proc = HOOKPROC(_cb)
            self._mouse_hook_handle = _user32.SetWindowsHookExW(WH_MOUSE_LL, self._mouse_hook_proc, 0, 0)
            if not self._mouse_hook_handle:
                return
            msg = wintypes.MSG()
            while not self._shutting_down and _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
            try:
                _user32.UnhookWindowsHookEx(self._mouse_hook_handle)
            except Exception:
                pass
            self._mouse_hook_handle = None

        threading.Thread(target=_hook_loop, daemon=True, name="trans-MouseHook").start()

    @staticmethod
    def _point_in_rect(x: int, y: int, rect: tuple[int, int, int, int] | None) -> bool:
        return rect is not None and rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]

    def _on_mouse_wheel(self, cx: int, cy: int) -> None:
        if not self.enabled or self.mode == "en" or self.snipper.overlay is not None or self._screenshot_tool_active:
            return
        if self._is_browser_dom_target(self._active_proc):
            return
        if not self._active_rect or not self._point_in_rect(cx, cy, self._active_rect):
            return

        # UIA 窗口：无需隐藏覆盖层，立即加速一拍 UIA 坐标同步！
        if self._uia_support.get(self._active_hwnd) == "uia":
            self._last_uia_poll_at = 0.0
            return

        # OCR 兜底窗口：滚动瞬间隐藏旧框防错位，停顿 260ms 后精准重扫
        if self.overlay.visible:
            self.overlay.hide()
        if self.cfg.auto_refresh:
            self._scroll_settle_at = time.monotonic() + 0.26

    def _on_mouse_click(self, cx: int, cy: int) -> None:
        if not self.enabled or self.mode == "en" or self.snipper.overlay is not None or self._screenshot_tool_active:
            return
        if self._is_browser_dom_target(self._active_proc):
            return
        pw, ph = self.pill._cur_size()
        if self.pill.visible and self.pill.x <= cx <= self.pill.x + pw and self.pill.y <= cy <= self.pill.y + ph:
            return
        if self._active_rect and self._point_in_rect(cx, cy, self._active_rect) and self.cfg.auto_refresh:
            if self._uia_support.get(self._active_hwnd) == "uia":
                self._last_uia_poll_at = 0.0
            else:
                self._click_settle_at = time.monotonic() + 0.42

    # ---------- 活动窗口追踪 & 核心实时翻译管线（UIA 优先 + OCR 兜底） ----------

    def _refresh_active_window_info(self) -> None:
        fg = win32gui.GetForegroundWindow()
        if fg and self._is_screenshot_tool(fg):
            self._screenshot_tool_active = True
            return
        self._screenshot_tool_active = False

        if fg and not self._is_ignored_window(fg):
            rect = get_window_visual_rect(fg)
            if rect:
                self._active_hwnd = fg
                self._active_proc = get_process_name(fg)
                self._active_rect = rect
                return
        if self._active_hwnd and not self._is_ignored_window(self._active_hwnd):
            self._active_rect = get_window_visual_rect(self._active_hwnd)
        else:
            self._active_hwnd = 0
            self._active_rect = None

    def _ensure_window_theme(self, hwnd: int, rect: tuple[int, int, int, int]) -> WindowThemePalette:
        pal = self._window_themes.get(hwnd)
        if pal is not None:
            return pal
        # 仅在该窗口第一次进入翻译时抓一次底图采样主题色（之后永不反复隐藏截屏）
        img = grab_rect_safe(rect) if not self.overlay.visible else None
        pal = WindowThemePalette(img)
        if len(self._window_themes) > 24:
            self._window_themes.clear()
        self._window_themes[hwnd] = pal
        return pal

    def _lookup_cached_translations(self, texts: list[str]) -> tuple[dict[str, str], list[str]]:
        found: dict[str, str] = {}
        need_db: list[str] = []
        with self._cache_lock:
            for t in texts:
                if t in self._mem_cache:
                    found[t] = self._mem_cache[t]
                else:
                    need_db.append(t)

        if need_db:
            db_hits = self.translator.cache.get_many(need_db)
            if db_hits:
                with self._cache_lock:
                    self._mem_cache.update(db_hits)
                found.update(db_hits)

        missing = [t for t in texts if t not in found]
        return found, missing

    def _enqueue_missing_translations(self, missing: list[str], context_hint: str) -> None:
        to_fetch: list[str] = []
        with self._cache_lock:
            for t in missing:
                if t not in self._mem_cache and t not in self._inflight_texts:
                    self._inflight_texts.add(t)
                    to_fetch.append(t)
        if not to_fetch:
            return

        self._post_ui(lambda: self.pill.set_engine_state("busy"))

        def _api_worker():
            try:
                res = self.translator.translate_batch(to_fetch, context_hint=context_hint)
                if res:
                    with self._cache_lock:
                        self._mem_cache.update(res)
            except Exception as e:
                print(f"[trans][API] 后台增量翻译异常: {e}")
            finally:
                with self._cache_lock:
                    for t in to_fetch:
                        self._inflight_texts.discard(t)

                def _after_api():
                    # 强制下一拍立即重绘把刚翻好的新条目补到屏幕上
                    self._last_uia_layout_sig = None
                    self._last_uia_poll_at = 0.0
                    if self.mode != "en" and not self._inflight_texts:
                        self.pill.set_engine_state(
                            "browser" if self._is_browser_dom_target(self._active_proc) else "desktop"
                        )

                self._post_ui(_after_api)

        self._api_pool.submit(_api_worker)

    def _trigger_live_sync(self, force_ocr_loader: bool = False) -> None:
        """统一调度入口：支持 UIA 的软件走无闪烁实时控件树；不支持 UIA 的软件自动降级 OCR"""
        if not self.enabled or self.mode == "en" or self.snipper.overlay is not None or self._screenshot_tool_active:
            return
        self._refresh_active_window_info()
        hwnd = self._active_hwnd
        rect = self._active_rect
        proc = self._active_proc
        if not hwnd or not rect:
            self.overlay.hide()
            return
        if self._is_browser_dom_target(proc):
            self.overlay.hide()
            self.pill.set_engine_state("browser")
            return

        support = self._uia_support.get(hwnd)
        if support == "ocr" or not self.uia.ready:
            self._trigger_ocr_fallback(show_loader=force_ocr_loader)
            return

        self._trigger_uia_poll(hwnd, rect, proc, force_ocr_loader=force_ocr_loader)

    def _trigger_uia_poll(
        self,
        hwnd: int,
        rect: tuple[int, int, int, int],
        proc: str,
        force_ocr_loader: bool = False,
    ) -> None:
        if self._uia_poll_busy:
            return
        self._uia_poll_busy = True
        self._last_uia_poll_at = time.monotonic()
        title = get_window_title(hwnd)
        mode_snapshot = self.mode

        def _uia_worker():
            try:
                palette = self._ensure_window_theme(hwnd, rect)
                total_controls, all_blocks = self.uia.extract_blocks(hwnd, rect, theme_sampler=palette.sample)
                translatable = [b for b in all_blocks if needs_translation(b.text)]
                texts = list(dict.fromkeys(b.text for b in translatable))
                cached_map, missing = self._lookup_cached_translations(texts)
                for b in translatable:
                    zh = cached_map.get(b.text)
                    if zh:
                        b.translation = zh
            except Exception as e:
                print(f"[trans][UIA] 轮询异常: {e}")
                total_controls, translatable, missing = 0, [], []

            def _apply_uia():
                self._uia_poll_busy = False
                if self.mode == "en" or self.snipper.overlay is not None or self._screenshot_tool_active:
                    return
                if hwnd != self._active_hwnd or rect != self._active_rect:
                    return

                # 判定该软件是否支持 UIA（Electron 首次查询会懒初始化无障碍树，允许探测 2 拍）
                prev_state = self._uia_support.get(hwnd)
                if total_controls >= 6 or len(translatable) >= 2:
                    self._uia_support[hwnd] = "uia"
                else:
                    if prev_state is None:
                        self._uia_support[hwnd] = "probe1"
                        # 给 Electron 220ms 激活无障碍树再探一次
                        self._last_uia_poll_at = time.monotonic()
                        return
                    elif prev_state == "probe1":
                        # 连续两拍都几乎没有 UIA 控件 -> 判定为自绘/游戏/扫描图软件，平滑切到 OCR 兜底
                        self._uia_support[hwnd] = "ocr"
                        self._trigger_ocr_fallback(show_loader=force_ocr_loader)
                        return

                # 异步把新出现的未缓存英文送去大模型/免费引擎翻译（不清空当前已有译文！）
                if missing:
                    self._enqueue_missing_translations(missing, context_hint=f"桌面软件 {proc} ({title[:40]})")

                ready_blocks = [b for b in translatable if b.translation]
                layout_sig = (
                    hwnd,
                    rect,
                    self.mode,
                    tuple((b.x1, b.y1, b.x2, b.y2, b.translation) for b in ready_blocks),
                )

                self._rendered_hwnd = hwnd
                self._rendered_rect = rect
                self._rendered_blocks = ready_blocks
                self._rendered_mode = self.mode

                if layout_sig != self._last_uia_layout_sig:
                    self._last_uia_layout_sig = layout_sig
                    if not self._alt_peeking:
                        if ready_blocks:
                            self.overlay.render_blocks(rect, ready_blocks, self.mode, self.cfg.overlay_opacity)
                            self.pill.bring_to_top()
                        else:
                            # 当前视野内全都是中文（没有需要翻译的英文控件）-> 保持干净隐藏，绝不留脏框！
                            self.overlay.hide()

                if not missing and not self._inflight_texts:
                    self.pill.set_engine_state("desktop")

            self._post_ui(_apply_uia)

        self._uia_poll_pool.submit(_uia_worker)

    # ---------- OCR 兜底管线（仅用于不支持 UIA 的软件：游戏/图片/扫描 PDF） ----------

    def _trigger_ocr_fallback(self, show_loader: bool = False, check_diff_only: bool = False) -> None:
        if self.mode == "en" or self.snipper.overlay is not None or self._screenshot_tool_active:
            return
        self._refresh_active_window_info()
        hwnd = self._active_hwnd
        rect = self._active_rect
        proc = self._active_proc
        if not hwnd or not rect:
            self.overlay.hide()
            return
        if self._is_browser_dom_target(proc):
            self.overlay.hide()
            self.pill.set_engine_state("browser")
            return

        self._job_seq += 1
        seq = self._job_seq
        title = get_window_title(hwnd)
        prev_sig = self._rendered_sig
        self._ocr_busy = True
        self.pill.set_engine_state("busy")

        was_visible = self.overlay.visible
        if was_visible:
            self.overlay.hide()

        def _after_hide_grab():
            if seq != self._job_seq or self._shutting_down:
                return

            def _worker():
                if seq != self._job_seq or self._shutting_down:
                    return
                img = grab_rect_safe(rect)
                if img is None or seq != self._job_seq:
                    self._post_ui(lambda: self._finish_empty_ocr(seq, restore_prev=was_visible))
                    return

                sig = make_thumbnail_sig(img)
                if check_diff_only and prev_sig is not None and thumb_diff_score(sig, prev_sig) < 3.2:
                    self._post_ui(lambda: self._finish_empty_ocr(seq, restore_prev=True))
                    return

                if show_loader:
                    eng_name = self.cfg.active_engine_label()
                    self._post_ui(
                        lambda: self.overlay.show_loading(rect, f"{eng_name} 正在翻译当前界面…")
                        if seq == self._job_seq and self.mode != "en"
                        else None
                    )

                try:
                    blocks = self.ocr.recognize_blocks(img)
                    if seq != self._job_seq:
                        return
                    need_texts = [b.text for b in blocks if needs_translation(b.text)]
                    translations = self.translator.translate_batch(
                        need_texts,
                        context_hint=f"桌面软件 {proc} ({title[:40]})",
                    )
                    if translations:
                        with self._cache_lock:
                            self._mem_cache.update(translations)
                    for b in blocks:
                        zh = translations.get(b.text.strip())
                        if zh:
                            b.translation = zh
                    err = self.translator.last_error
                except Exception as e:
                    blocks = []
                    err = str(e)

                def _apply():
                    if seq != self._job_seq or self.mode == "en" or self.snipper.overlay is not None:
                        return
                    self._ocr_busy = False
                    self._refresh_active_window_info()
                    if self._is_browser_dom_target(self._active_proc):
                        self.overlay.hide()
                        self.pill.set_engine_state("browser")
                        return
                    if not self._screenshot_tool_active and (self._active_hwnd != hwnd or self._active_rect != rect):
                        self._trigger_live_sync(force_ocr_loader=False)
                        return

                    self._rendered_hwnd = hwnd
                    self._rendered_rect = rect
                    self._rendered_blocks = blocks
                    self._rendered_mode = self.mode
                    self._rendered_sig = sig
                    self._pending_change_since = 0.0

                    banner = f"翻译提示：{err[:60]}" if (err and not any(b.translation for b in blocks)) else ""
                    if not self._alt_peeking:
                        self.overlay.render_blocks(rect, blocks, self.mode, self.cfg.overlay_opacity, status_banner=banner)
                        self.pill.bring_to_top()
                    self.pill.set_engine_state("error" if banner else "desktop")

                self._post_ui(_apply)

            self._ocr_pool.submit(_worker)

        self.root.after(25 if was_visible else 1, _after_hide_grab)

    def _finish_empty_ocr(self, seq: int, restore_prev: bool = False) -> None:
        if seq == self._job_seq:
            self._ocr_busy = False
            if restore_prev and self.mode != "en" and self._rendered_blocks and self._rendered_rect and not self._alt_peeking:
                self.overlay.render_blocks(self._rendered_rect, self._rendered_blocks, self.mode, self.cfg.overlay_opacity)
            self.pill.set_engine_state("desktop" if self.mode != "en" else "idle")

    # ---------- 主监控循环 ----------

    def _tick_loop(self) -> None:
        if self._shutting_down:
            return
        try:
            self._tick_once()
        except Exception as e:
            print(f"[trans] tick 异常: {e}")
        self.root.after(110, self._tick_loop)

    def _tick_once(self) -> None:
        # 只要用户未主动隐藏，始终确保悬浮工具条显示在最顶层（哪怕切了 EN 模式或新软件窗口覆盖）
        if self.pill.visible and not self._screenshot_tool_active and self.snipper.overlay is None:
            self.pill.bring_to_top()

        if not self.enabled or self.mode == "en" or self.snipper.overlay is not None:
            if self.overlay.visible:
                self.overlay.hide()
            return

        # 1. 按住 Alt 键临时透视底层原英文
        alt_down = bool(_user32.GetAsyncKeyState(VK_MENU) & 0x8000)
        if alt_down and not self._alt_peeking:
            self._alt_peeking = True
            if self.overlay.visible:
                self.overlay.hide()
        elif not alt_down and self._alt_peeking:
            self._alt_peeking = False
            if (
                self._rendered_blocks
                and self._rendered_rect == self._active_rect
                and not self._is_browser_dom_target(self._active_proc)
            ):
                self.overlay.render_blocks(self._rendered_rect, self._rendered_blocks, self.mode, self.cfg.overlay_opacity)

        # 2. 活动窗口检测
        prev_hwnd = self._active_hwnd
        prev_rect = self._active_rect
        self._refresh_active_window_info()

        if self._screenshot_tool_active:
            return

        if self._is_browser_dom_target(self._active_proc):
            if self.overlay.visible:
                self.overlay.hide()
            self.pill.set_engine_state("browser")
            if prev_hwnd != self._active_hwnd:
                self.bridge.broadcast_mode(self.mode)
            return

        if not self._active_hwnd or not self._active_rect:
            if self.overlay.visible:
                self.overlay.hide()
            return

        now = time.monotonic()

        # 窗口切换/移动/缩放
        if self._active_hwnd != prev_hwnd or self._active_rect != prev_rect:
            if self.overlay.visible:
                self.overlay.hide()
            self._last_uia_layout_sig = None
            self._scroll_settle_at = 0.0
            self._click_settle_at = 0.0
            self._pending_change_since = now
            return

        if self._pending_change_since > 0:
            if now - self._pending_change_since >= 0.20:
                self._pending_change_since = 0.0
                self._trigger_live_sync(force_ocr_loader=(self._rendered_hwnd != self._active_hwnd))
            return

        # 3. UIA 实时连续跟踪模式（核心！每 220ms 读取最新存在的文字与精确坐标，无论是否滑动都稳如原生）
        support = self._uia_support.get(self._active_hwnd)
        if support != "ocr" and self.uia.ready and not self._alt_peeking:
            poll_interval = 0.22 if self.cfg.auto_refresh else 1.2
            if not self._uia_poll_busy and (now - self._last_uia_poll_at >= poll_interval):
                self._trigger_uia_poll(self._active_hwnd, self._active_rect, self._active_proc, force_ocr_loader=False)
            return

        # 4. 非 UIA 窗口的 OCR 兜底刷新触发
        if self._scroll_settle_at > 0 and now >= self._scroll_settle_at and not self._ocr_busy and not self._alt_peeking:
            self._scroll_settle_at = 0.0
            self._click_settle_at = 0.0
            self._trigger_ocr_fallback(show_loader=False, check_diff_only=False)
            return

        if self._click_settle_at > 0 and now >= self._click_settle_at and not self._ocr_busy and not self._alt_peeking:
            self._click_settle_at = 0.0
            self._trigger_ocr_fallback(show_loader=False, check_diff_only=True)

    # ---------- F2 截图单次查词 / 句子翻译 ----------

    def trigger_snip(self) -> None:
        if self.snipper.overlay is None:
            self.overlay.hide()
            self.root.after(40, self.snipper.start)

    def _on_snip_cancel(self) -> None:
        if self.mode != "en" and self._rendered_blocks and self._rendered_rect and not self._is_browser_dom_target(self._active_proc):
            self.overlay.render_blocks(self._rendered_rect, self._rendered_blocks, self.mode, self.cfg.overlay_opacity)

    def on_snipped(self, cropped_img: Image.Image, pos: tuple[int, int]) -> None:
        self.card.show_tip("正在识别选区文字…", pos)

        def _async_ocr_and_lookup():
            try:
                text = self.ocr.recognize(cropped_img)
            except Exception as e:
                text = ""
                print(f"[trans] 框选 OCR 异常: {e}")

            def _after_ocr():
                if not text:
                    self.card.show_tip("未识别到清晰文字，请稍微框宽一点", pos)
                    return
                cleaned = self.dict_engine.clean_word(text)
                if self.dict_engine.is_single_word(cleaned):
                    entry = self.dict_engine.lookup(cleaned)
                    if entry:
                        self.card.show_word(entry, pos)
                        return
                self.card.show_translation(text, f"{self.cfg.active_engine_label()} 正在翻译中…", pos)

                def _async_trans():
                    trans = self.translator.translate_one(text, context_hint="截图框选句子/段落")
                    self._post_ui(lambda: self.card.update_translation(trans))

                threading.Thread(target=_async_trans, daemon=True, name="trans-SnipTrans").start()

            self._post_ui(_after_ocr)

        threading.Thread(target=_async_ocr_and_lookup, daemon=True, name="trans-SnipOCR").start()

    # ---------- 设置与全局快捷键 ----------

    def open_settings(self) -> None:
        if self._settings_win and self._settings_win.winfo_exists():
            self._settings_win.lift()
            self._settings_win.focus_force()
            return
        self._settings_win = SettingsDialog(
            self.root,
            self.cfg,
            self.translator,
            ext_connected_fn=lambda: self.bridge.has_connected_extension,
            on_saved=self._on_settings_saved,
            post_ui=self._post_ui,
        )

    def _on_settings_saved(self, new_cfg: AppConfig) -> None:
        self.cfg = new_cfg
        if bool(new_cfg.enabled) != self.enabled:
            self.set_enabled(bool(new_cfg.enabled), from_user=False)
            return
        self.tray.update_tooltip()
        if self.enabled and self.mode != "en":
            self.force_refresh()

    def _start_global_hotkeys(self) -> None:
        def _loop():
            specs = [
                (HOTKEY_TOGGLE_ENABLED, MOD_ALT, VK_P, "Alt+P"),
                (HOTKEY_CYCLE_MODE, MOD_ALT, VK_T, "Alt+T"),
                (HOTKEY_REFRESH, MOD_ALT, VK_R, "Alt+R"),
                (HOTKEY_TOGGLE_HIDE, MOD_ALT, VK_H, "Alt+H"),
                (HOTKEY_SNIP, 0, VK_F2, "F2"),
            ]
            for hid, mod, vk, label in specs:
                if not _user32.RegisterHotKey(None, hid, mod, vk):
                    print(f"[trans] 快捷键 {label} 注册失败（可能被其他软件占用）")

            msg = wintypes.MSG()
            while not self._shutting_down and _user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == 0x0312:
                    hid = msg.wParam
                    if hid == HOTKEY_TOGGLE_ENABLED:
                        self._post_ui(self.toggle_enabled)
                    elif hid == HOTKEY_CYCLE_MODE:
                        self._post_ui(self.cycle_mode)
                    elif hid == HOTKEY_REFRESH:
                        self._post_ui(self.force_refresh)
                    elif hid == HOTKEY_TOGGLE_HIDE:
                        self._post_ui(self.toggle_pill_visibility)
                    elif hid == HOTKEY_SNIP:
                        self._post_ui(self.trigger_snip)
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))

        threading.Thread(target=_loop, daemon=True, name="trans-Hotkeys").start()

    def quit_app(self) -> None:
        self._shutting_down = True
        for hid in (HOTKEY_SNIP, HOTKEY_CYCLE_MODE, HOTKEY_REFRESH, HOTKEY_TOGGLE_HIDE, HOTKEY_TOGGLE_ENABLED):
            try:
                _user32.UnregisterHotKey(None, hid)
            except Exception:
                pass
        if self._mouse_hook_handle:
            try:
                _user32.UnhookWindowsHookEx(self._mouse_hook_handle)
            except Exception:
                pass
        for fn in (
            self.tray.destroy,
            self.overlay.destroy,
            self.pill.destroy,
            self.bridge.stop,
            self.uia.close,
            self.ocr.close,
            self.translator.cache.close,
        ):
            try:
                fn()
            except Exception:
                pass
        for pool in (self._uia_poll_pool, self._api_pool, self._ocr_pool):
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        _cleanup_pid_file()
        try:
            self.root.destroy()
        except Exception:
            pass
        os._exit(0)

    def run(self) -> None:
        self.root.mainloop()


if __name__ == "__main__":
    _setup_crash_logging()
    _replace_existing_instance()
    app = TransDesktopApp()
    app.run()
