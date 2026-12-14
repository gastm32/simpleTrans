"""
悬浮释义卡片窗口 (支持固定贴图 Pin、发音、复制，多显示器工作区自适应)
"""
import ctypes
from ctypes import wintypes
import tkinter as tk
from tkinter import ttk
from tts import speak_word

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", RECT),
        ("rcWork", RECT),
        ("dwFlags", wintypes.DWORD),
    ]


def get_work_area(x, y):
    """获取给定屏幕坐标所在显示器的可用工作区 (避开任务栏)"""
    try:
        pt = POINT(int(x), int(y))
        hmon = ctypes.windll.user32.MonitorFromPoint(pt, 2)  # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        ctypes.windll.user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        w = mi.rcWork
        return (w.left, w.top, w.right, w.bottom)
    except Exception:
        return (0, 0, 1920, 1080)


class WordCard(tk.Toplevel):
    def __init__(self, master, x=200, y=200):
        super().__init__(master)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.configure(bg="#ffffff")
        
        self.is_pinned = False
        self.drag_start_x = 0
        self.drag_start_y = 0

        # 外框边线与阴影感
        self.border_frame = tk.Frame(self, bg="#cbd5e1", padx=1, pady=1)
        self.border_frame.pack(fill=tk.BOTH, expand=True)

        self.main_frame = tk.Frame(self.border_frame, bg="#ffffff", padx=14, pady=12)
        self.main_frame.pack(fill=tk.BOTH, expand=True)

        # 1. 顶部操作栏 (可拖动)
        self.header_frame = tk.Frame(self.main_frame, bg="#ffffff", cursor="fleur")
        self.header_frame.pack(fill=tk.X)
        self.header_frame.bind("<ButtonPress-1>", self._start_drag)
        self.header_frame.bind("<B1-Motion>", self._on_drag)

        self.word_label = tk.Label(
            self.header_frame, text="", font=("Segoe UI", 13, "bold"),
            fg="#1e3a8a", bg="#ffffff", anchor="w", cursor="fleur"
        )
        self.word_label.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.word_label.bind("<ButtonPress-1>", self._start_drag)
        self.word_label.bind("<B1-Motion>", self._on_drag)

        # 功能按钮栏
        self.btn_sound = tk.Button(
            self.header_frame, text="🔊", font=("Segoe UI Emoji", 10),
            bg="#ffffff", fg="#475569", relief=tk.FLAT, cursor="hand2", bd=0, padx=4
        )
        self.btn_sound.pack(side=tk.LEFT, padx=2)

        self.btn_copy = tk.Button(
            self.header_frame, text="📋", font=("Segoe UI Emoji", 10),
            bg="#ffffff", fg="#475569", relief=tk.FLAT, cursor="hand2", bd=0, padx=4,
            command=self._copy_text
        )
        self.btn_copy.pack(side=tk.LEFT, padx=2)

        self.btn_pin = tk.Button(
            self.header_frame, text="📌", font=("Segoe UI Emoji", 10),
            bg="#ffffff", fg="#94a3b8", relief=tk.FLAT, cursor="hand2", bd=0, padx=4,
            command=self._toggle_pin
        )
        self.btn_pin.pack(side=tk.LEFT, padx=2)

        self.btn_close = tk.Button(
            self.header_frame, text="✕", font=("Segoe UI", 10, "bold"),
            bg="#ffffff", fg="#94a3b8", relief=tk.FLAT, cursor="hand2", bd=0, padx=4,
            command=self.close
        )
        self.btn_close.pack(side=tk.LEFT, padx=2)

        # 2. 音标与标签栏
        self.meta_frame = tk.Frame(self.main_frame, bg="#ffffff")
        self.meta_frame.pack(fill=tk.X, pady=(4, 0))

        self.phonetic_label = tk.Label(
            self.meta_frame, text="", font=("Segoe UI", 10),
            fg="#0e7490", bg="#ffffff"
        )
        self.phonetic_label.pack(side=tk.LEFT)

        self.tags_frame = tk.Frame(self.meta_frame, bg="#ffffff")
        self.tags_frame.pack(side=tk.LEFT, padx=8)

        # 3. 词形还原提示栏
        self.hint_label = tk.Label(
            self.main_frame, text="", font=("Segoe UI", 9),
            fg="#64748b", bg="#ffffff", anchor="w"
        )

        # 分割线
        self.sep = tk.Frame(self.main_frame, height=1, bg="#e2e8f0")
        self.sep.pack(fill=tk.X, pady=8)

        # 4. 中文释义/长段译文内容栏（带自动限高与滚动条，长段落绝不撑爆屏幕）
        self.text_container = tk.Frame(self.main_frame, bg="#ffffff")
        self.text_container.pack(fill=tk.BOTH, expand=True)

        self.trans_scroll = tk.Scrollbar(self.text_container, orient=tk.VERTICAL)
        self.trans_box = tk.Text(
            self.text_container,
            font=("Microsoft YaHei UI", 10),
            fg="#1e293b",
            bg="#ffffff",
            relief=tk.FLAT,
            wrap=tk.WORD,
            width=42,
            height=4,
            bd=0,
            highlightthickness=0,
            yscrollcommand=self.trans_scroll.set,
        )
        self.trans_scroll.config(command=self.trans_box.yview)
        self.trans_box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.trans_box.config(state=tk.DISABLED)

        # 5. 变形信息栏
        self.exchange_label = tk.Label(
            self.main_frame, text="", font=("Segoe UI", 8),
            fg="#94a3b8", bg="#ffffff", anchor="w", wraplength=320
        )

        self.bind("<Escape>", lambda e: self.close())
        self.current_text = ""
        self.copy_payload = ""
        self._pos_at(x, y)

    def show_word(self, entry: dict, at_pos=(200, 200)):
        self.current_text = entry["display"]
        self.copy_payload = entry["display"]
        display_word = entry["display"]
        if entry.get("lemmatized") and entry.get("base"):
            display_word = f"{entry['display']} ({entry['base']})"

        self.word_label.config(text=display_word)
        self.btn_sound.config(command=lambda: speak_word(entry["base"] or entry["word"]))

        # 音标
        ph = entry.get("phonetic", "")
        self.phonetic_label.config(text=f"/{ph}/" if ph else "")

        # 标签
        for widget in self.tags_frame.winfo_children():
            widget.destroy()
        for t in entry.get("tags", []):
            tag_lbl = tk.Label(
                self.tags_frame, text=t, font=("Microsoft YaHei UI", 8),
                fg="#2563eb", bg="#eff6ff", padx=4, pady=1, relief=tk.SOLID, bd=1
            )
            tag_lbl.pack(side=tk.LEFT, padx=2)

        # 变形提示
        if entry.get("lemmatized"):
            self.hint_label.config(text=f"「{entry['display']}」→ 原形 {entry['base']}")
            self.hint_label.pack(fill=tk.X, pady=(2, 0))
        else:
            self.hint_label.pack_forget()

        # 释义
        trans = entry.get("translation", "").strip()
        self._set_body_text(trans)

        # 词形变形
        exc = entry.get("exchange", "")
        if exc:
            self.exchange_label.config(text=f"变形: {exc}")
            self.exchange_label.pack(fill=tk.X, pady=(6, 0))
        else:
            self.exchange_label.pack_forget()

        self._pos_at(at_pos[0], at_pos[1])
        self.deiconify()
        self.attributes("-topmost", True)
        self.lift()
        self.focus_force()

    def show_translation(self, source_text: str, trans_text: str, at_pos=(200, 200)):
        self.current_text = source_text
        self.copy_payload = trans_text
        self.word_label.config(text="Kimi 翻译")
        self.btn_sound.config(command=lambda: speak_word(source_text))
        self.phonetic_label.config(text="")
        for w in self.tags_frame.winfo_children():
            w.destroy()
        self.hint_label.pack_forget()
        self.exchange_label.pack_forget()

        full_content = f"原文:\n{source_text}\n\n译文:\n{trans_text}"
        self._set_body_text(full_content)

        self._pos_at(at_pos[0], at_pos[1])
        self.deiconify()
        self.attributes("-topmost", True)
        self.lift()
        self.focus_force()

    def update_translation(self, trans_text: str):
        self.copy_payload = trans_text
        full_content = f"原文:\n{self.current_text}\n\n译文:\n{trans_text}"
        self._set_body_text(full_content)

    def show_tip(self, tip_text: str, at_pos=(200, 200)):
        self.current_text = ""
        self.copy_payload = ""
        self.word_label.config(text="提示")
        self.btn_sound.config(command=lambda: None)
        self.phonetic_label.config(text="")
        for w in self.tags_frame.winfo_children():
            w.destroy()
        self.hint_label.pack_forget()
        self.exchange_label.pack_forget()
        self._set_body_text(tip_text)
        self._pos_at(at_pos[0], at_pos[1])
        self.deiconify()
        self.attributes("-topmost", True)
        self.lift()
        self.focus_force()

    def _set_body_text(self, content: str):
        self.trans_box.config(state=tk.NORMAL)
        self.trans_box.delete("1.0", tk.END)
        self.trans_box.insert("1.0", content)
        # 按内容行数自适应高度（最多 14 行，超出显示滚动条）
        est_lines = sum(max(1, (len(line) // 26) + 1) for line in content.split("\n"))
        show_h = max(2, min(14, est_lines + 1))
        self.trans_box.config(height=show_h, state=tk.DISABLED)
        if est_lines > 13:
            self.trans_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        else:
            self.trans_scroll.pack_forget()

    def _pos_at(self, x, y):
        self.update_idletasks()
        w = max(340, self.winfo_reqwidth())
        h = self.winfo_reqheight()

        left, top, right, bottom = get_work_area(x, y)

        # 边缘防溢出处理：自适应当前光标/截图所在显示器的工作区
        px = min(max(left + 10, x), right - w - 10)
        py = y + 10
        if py + h > bottom - 10:
            py = max(top + 10, y - h - 10)

        self.geometry(f"{w}x{h}+{int(px)}+{int(py)}")

    def _start_drag(self, event):
        self.drag_start_x = event.x_root - self.winfo_x()
        self.drag_start_y = event.y_root - self.winfo_y()

    def _on_drag(self, event):
        x = event.x_root - self.drag_start_x
        y = event.y_root - self.drag_start_y
        self.geometry(f"+{x}+{y}")

    def _toggle_pin(self):
        self.is_pinned = not self.is_pinned
        if self.is_pinned:
            self.btn_pin.config(fg="#2563eb", text="📌 [已固定]")
        else:
            self.btn_pin.config(fg="#94a3b8", text="📌")

    def _copy_text(self):
        payload = self.copy_payload or self.current_text
        if payload:
            self.clipboard_clear()
            self.clipboard_append(payload)
            old = self.btn_copy.cget("text")
            self.btn_copy.config(text="✓")
            self.after(1000, lambda: self.btn_copy.config(text=old))

    def close(self):
        self.withdraw()
