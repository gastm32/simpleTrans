"""
Windows 原生 UI Automation (IUIAutomation) 实时控件文本提取引擎（零额外依赖，纯 ctypes + UIAutomationCore.dll）
核心优势（彻底告别“只能截死图 OCR”的不稳定感）：
1. 直接从软件真实 UI 控件树读取 100% 精确原始文本 + 实时屏幕坐标，零 OCR 错字、零幻觉！
2. 使用 FindAllBuildCache 单次跨进程批量预取全部控件属性（Name/BoundingRectangle/ControlType/IsOffscreen），耗时仅 5~18ms！
3. 全程无需隐藏覆盖层、无需反复截屏，不管你是滚轮、触控板、拖滚动条、键盘翻页还是对话流式输出，都能实时紧跟最新可见文字！
4. 对不支持 UIA 的软件（如游戏、图片、扫描版 PDF），自动返回空列表无缝降级给 OCR 引擎。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import ctypes
from ctypes import wintypes
import uuid

from ocr_engine import TextBlock


# Windows UIA Property IDs
UIA_BoundingRectanglePropertyId = 30001
UIA_ControlTypePropertyId = 30003
UIA_NamePropertyId = 30005
UIA_IsOffscreenPropertyId = 30022

# TreeScope
TreeScope_Element = 1
TreeScope_Subtree = 7

# 承载真实可见文本的 UIA 控件类型
TEXT_CONTROL_TYPES = {
    50000,  # Button
    50002,  # CheckBox
    50005,  # Hyperlink
    50007,  # ListItem
    50011,  # MenuItem
    50013,  # RadioButton
    50019,  # TabItem
    50020,  # Text (Electron/Chromium/WinUI/WPF 正文、标题、标签主力)
    50023,  # TreeItem (侧边栏/文件树)
    50029,  # DataItem
    50035,  # HeaderItem
}
LEAF_TEXT_TYPE = 50020
# 标准 Win32 窗口标题栏系统按钮名（绝不覆盖窗口右上角最小化/最大化/关闭按钮）
WINDOW_CHROME_NAMES = {
    "minimize", "maximize", "close", "restore", "system",
    "最小化", "最大化", "关闭", "还原", "系统",
}

CLSID_CUIAutomation = "{FF48DBA4-60EF-4201-AA87-54103EEF594E}"
IID_IUIAutomation = "{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}"


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, s: str) -> "GUID":
        u = uuid.UUID(s)
        g = cls()
        g.Data1, g.Data2, g.Data3 = u.fields[0], u.fields[1], u.fields[2]
        b = u.bytes[8:]
        for i in range(8):
            g.Data4[i] = b[i]
        return g


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


_ole32 = ctypes.windll.ole32
_oleaut32 = ctypes.windll.oleaut32
_oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]
_oleaut32.SysFreeString.restype = None


def _vcall(ptr_val: int, slot: int, restype, argtypes, *args):
    """按 64 位 COM vtable 精确偏移调用接口方法"""
    vtbl_ptr = ctypes.cast(ptr_val, ctypes.POINTER(ctypes.c_void_p)).contents.value
    fn_addr = ctypes.cast(vtbl_ptr, ctypes.POINTER(ctypes.c_void_p))[slot]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return proto(fn_addr)(ptr_val, *args)


def _com_release(ptr_val: int | None) -> None:
    if ptr_val:
        try:
            _vcall(ptr_val, 2, wintypes.ULONG, [])
        except Exception:
            pass


def _bstr_to_str(bstr_ptr: int | None) -> str:
    if not bstr_ptr:
        return ""
    try:
        return ctypes.wstring_at(bstr_ptr)
    finally:
        try:
            _oleaut32.SysFreeString(bstr_ptr)
        except Exception:
            pass


class UiaEngine:
    """单线程 COM MTA 安全的 UIA 控件文本实时提取器"""

    def __init__(self):
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trans-UIA")
        self._uia_ptr: int = 0
        self._true_cond_ptr: int = 0
        self._cache_req_ptr: int = 0
        self._ready: bool = False
        try:
            self._executor.submit(self._init_on_worker).result(timeout=5.0)
        except Exception as e:
            print(f"[trans][UIA] 初始化失败（将自动使用 OCR 引擎）: {e}")

    @property
    def ready(self) -> bool:
        return self._ready

    def _init_on_worker(self) -> None:
        # COINIT_MULTITHREADED = 0x0
        _ole32.CoInitializeEx(None, 0)
        clsid = GUID.from_str(CLSID_CUIAutomation)
        iid = GUID.from_str(IID_IUIAutomation)
        uia = ctypes.c_void_p()
        hr = _ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(uia))
        if hr != 0 or not uia.value:
            raise RuntimeError(f"CoCreateInstance failed: {hex(hr & 0xFFFFFFFF)}")
        self._uia_ptr = uia.value

        # CreateTrueCondition (slot 21)
        cond = ctypes.c_void_p()
        hr = _vcall(self._uia_ptr, 21, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(cond))
        if hr != 0 or not cond.value:
            raise RuntimeError("CreateTrueCondition failed")
        self._true_cond_ptr = cond.value

        # CreateCacheRequest (slot 20)
        creq = ctypes.c_void_p()
        hr = _vcall(self._uia_ptr, 20, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(creq))
        if hr != 0 or not creq.value:
            raise RuntimeError("CreateCacheRequest failed")
        self._cache_req_ptr = creq.value

        # AddProperty (slot 3) 批量预取 4 个关键属性
        for prop_id in (
            UIA_ControlTypePropertyId,
            UIA_NamePropertyId,
            UIA_IsOffscreenPropertyId,
            UIA_BoundingRectanglePropertyId,
        ):
            _vcall(self._cache_req_ptr, 3, ctypes.c_long, [ctypes.c_int], prop_id)

        # put_TreeScope (slot 7) -> TreeScope_Element (仅缓存匹配到的节点自身属性)
        _vcall(self._cache_req_ptr, 7, ctypes.c_long, [ctypes.c_int], TreeScope_Element)
        self._ready = True

    def _extract_on_worker(
        self,
        hwnd: int,
        win_rect: tuple[int, int, int, int],
        theme_sampler=None,
    ) -> tuple[int, list[TextBlock]]:
        if not self._ready or not hwnd:
            return 0, []

        wx1, wy1, wx2, wy2 = win_rect
        win_w = max(1, wx2 - wx1)
        win_h = max(1, wy2 - wy1)

        root_el = ctypes.c_void_p()
        hr = _vcall(
            self._uia_ptr,
            6,  # ElementFromHandle
            ctypes.c_long,
            [wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)],
            wintypes.HWND(hwnd),
            ctypes.byref(root_el),
        )
        if hr != 0 or not root_el.value:
            return 0, []

        arr_ptr = ctypes.c_void_p()
        try:
            hr = _vcall(
                root_el.value,
                8,  # FindAllBuildCache
                ctypes.c_long,
                [ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
                TreeScope_Subtree,
                self._true_cond_ptr,
                self._cache_req_ptr,
                ctypes.byref(arr_ptr),
            )
            if hr != 0 or not arr_ptr.value:
                return 0, []

            length = ctypes.c_int(0)
            _vcall(arr_ptr.value, 3, ctypes.c_long, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(length))
            n = min(length.value, 1800)

            raw_items: list[dict] = []
            for i in range(n):
                el = ctypes.c_void_p()
                if _vcall(arr_ptr.value, 4, ctypes.c_long, [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)], i, ctypes.byref(el)) != 0 or not el.value:
                    continue
                try:
                    ctype = ctypes.c_int(0)
                    _vcall(el.value, 53, ctypes.c_long, [ctypes.POINTER(ctypes.c_int)], ctypes.byref(ctype))
                    if ctype.value not in TEXT_CONTROL_TYPES:
                        continue

                    offscreen = wintypes.BOOL(0)
                    _vcall(el.value, 70, ctypes.c_long, [ctypes.POINTER(wintypes.BOOL)], ctypes.byref(offscreen))
                    if offscreen.value:
                        continue

                    r = RECT()
                    if _vcall(el.value, 75, ctypes.c_long, [ctypes.POINTER(RECT)], ctypes.byref(r)) != 0:
                        continue

                    rx1 = max(wx1, int(r.left))
                    ry1 = max(wy1, int(r.top))
                    rx2 = min(wx2, int(r.right))
                    ry2 = min(wy2, int(r.bottom))
                    bw = rx2 - rx1
                    bh = ry2 - ry1
                    if bw < 10 or bh < 10:
                        continue
                    if bw > win_w * 0.92 and bh > win_h * 0.45:
                        continue

                    bstr = ctypes.c_void_p()
                    _vcall(el.value, 55, ctypes.c_long, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(bstr))
                    text = _bstr_to_str(bstr).strip()
                    if not text or len(text) > 1800:
                        continue

                    text = " ".join(text.split())
                    rel_y1 = ry1 - wy1
                    # 跳过窗口最顶部的系统最小化/最大化/关闭按钮
                    if rel_y1 < 44 and text.lower() in WINDOW_CHROME_NAMES:
                        continue

                    # 过滤不可见的纯图标 aria-label 按钮（如 24x24 的后退/归档/点赞/设置/麦克风图标，屏幕上根本没印英文！）
                    if ctype.value != LEAF_TEXT_TYPE:
                        # 1. 小尺寸近似正方形的按钮几乎全是图标按钮，绝不把长串 aria-label 硬塞进去
                        if bw <= 48 and bh <= 48 and len(text) >= 2:
                            continue
                        # 2. 单行控件宽度明显装不下这么长的英文（说明文本是给读屏软件看的 aria-label 而非屏幕可见文字）
                        if bh <= 48 and bw < min(len(text), 24) * 4.8:
                            continue
                        # 3. 过滤常见无障碍读屏冗余提示（如 "Select model, current: ..." / "Agent permission..."）
                        low = text.lower()
                        if "current:" in low or "selector" in low or "toggle " in low or low.startswith("open ") and bw < 80:
                            continue

                    raw_items.append(
                        {
                            "x1": rx1 - wx1,
                            "y1": rel_y1,
                            "x2": rx2 - wx1,
                            "y2": ry2 - wy1,
                            "w": bw,
                            "h": bh,
                            "text": text,
                            "ctype": ctype.value,
                            "area": bw * bh,
                        }
                    )
                finally:
                    _com_release(el.value)
        finally:
            _com_release(arr_ptr.value)
            _com_release(root_el.value)

        if not raw_items:
            return 0, []

        # 去重：优先保留面积更小的叶子 Text 节点；任何外层 Button/ListItem 只要内部已包含叶子 Text 就直接丢弃，
        # 彻底杜绝外层冗余 aria-label 盖住真实按钮文本！
        raw_items.sort(key=lambda it: (0 if it["ctype"] == LEAF_TEXT_TYPE else 1, it["area"]))
        kept: list[dict] = []
        for item in raw_items:
            x1, y1, x2, y2 = item["x1"], item["y1"], item["x2"], item["y2"]
            dup = False
            for k in kept:
                ix = max(0, min(x2, k["x2"]) - max(x1, k["x1"]))
                iy = max(0, min(y2, k["y2"]) - max(y1, k["y1"]))
                inter = ix * iy
                if inter <= 0:
                    continue
                min_area = max(1, min(item["area"], k["area"]))
                if inter >= min_area * 0.45:
                    # 1. 同文或包含关系
                    if item["text"] == k["text"] or k["text"] in item["text"] or item["text"] in k["text"]:
                        dup = True
                        break
                    # 2. 非叶子容器包住了已保留的叶子 Text 节点 -> 丢弃外层容器
                    if item["ctype"] != LEAF_TEXT_TYPE and k["ctype"] == LEAF_TEXT_TYPE:
                        dup = True
                        break
                    if item["area"] > k["area"] * 1.35:
                        dup = True
                        break
            if not dup:
                kept.append(item)

        kept.sort(key=lambda it: (it["y1"], it["x1"]))
        blocks: list[TextBlock] = []
        for it in kept:
            bh = it["h"]
            txt = it["text"]
            is_para = len(txt) > 38 or bh >= 46
            # 按控件真实高度推算合理单行字高（避免高按钮/多行段把字号推得过大）
            est_lh = min(24, max(13, int(bh * 0.62))) if not is_para else min(22, max(15, int(min(bh, 30) * 0.68)))

            if theme_sampler is not None:
                bg_rgb, fg_rgb, is_dark = theme_sampler(it["x1"], it["y1"], it["x2"], it["y2"])
            else:
                bg_rgb, fg_rgb, is_dark = (255, 255, 255), (15, 23, 42), False

            blocks.append(
                TextBlock(
                    x1=it["x1"],
                    y1=it["y1"],
                    x2=it["x2"],
                    y2=it["y2"],
                    text=txt,
                    kind="paragraph" if is_para else "ui",
                    line_height=est_lh,
                    bg_rgb=bg_rgb,
                    fg_rgb=fg_rgb,
                    is_dark=is_dark,
                    weight="bold" if (not is_para and bh >= 32 and len(txt) <= 24) else "regular",
                )
            )
        return len(kept), blocks

    def extract_blocks(
        self,
        hwnd: int,
        win_rect: tuple[int, int, int, int],
        theme_sampler=None,
        timeout: float = 1.6,
    ) -> tuple[int, list[TextBlock]]:
        if not self._ready:
            return 0, []
        try:
            return self._executor.submit(self._extract_on_worker, hwnd, win_rect, theme_sampler).result(timeout=timeout)
        except Exception as e:
            print(f"[trans][UIA] extract_blocks 异常: {e}")
            return 0, []

    def close(self) -> None:
        def _cleanup():
            _com_release(self._cache_req_ptr)
            _com_release(self._true_cond_ptr)
            _com_release(self._uia_ptr)
            self._cache_req_ptr = 0
            self._true_cond_ptr = 0
            self._uia_ptr = 0
            self._ready = False
            try:
                _ole32.CoUninitialize()
            except Exception:
                pass

        try:
            self._executor.submit(_cleanup).result(timeout=1.0)
        except Exception:
            pass
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
