"""
trans 设置与 API 管理窗口（Linear / Windows 11 Fluent 极简浅色美学）
- 干净柔和的浅色卡片层级，与 Windows 11 原生标题栏浑然一体，替换默认 Tk 图标为 trans 图标
- 左侧引擎列表采用现代卡片流，「+ 添加 API」紧贴最后一条引擎项下方，消除大面积空白
- 右侧支持一键点击常见大模型预设标签（Kimi / DeepSeek / OpenAI / Gemini / 硅基流动 / Ollama）
- 自绘高颜值平滑透明度滑块，告别老旧 Win95 风格控件
"""
from __future__ import annotations

import copy
import threading
import tkinter as tk
import uuid
from typing import Callable

from config import (
    API_PRESETS,
    ApiProfile,
    AppConfig,
    get_app_data_dir,
    is_autostart_enabled,
    save_config,
    set_autostart_enabled,
)
from llm_translator import KimiTranslator


# Linear / Win11 Fluent 极简浅色色板
C_BG = "#f4f6fa"           # 柔和底色
C_CARD = "#ffffff"         # 卡片纯白
C_BORDER = "#e5e7eb"       # 细微描边
C_BORDER_SUB = "#f1f5f9"   # 极淡分割线
C_INPUT_BG = "#f9fafb"     # 输入框底色
C_INPUT_FOCUS = "#ffffff"  # 聚焦白底
C_TEXT = "#111827"         # 主文字
C_TEXT_SUB = "#4b5563"     # 次文字
C_MUTED = "#9ca3af"        # 弱提示
C_PRIMARY = "#2563eb"      # 主蓝
C_PRIMARY_HOVER = "#1d4ed8"
C_PRIMARY_SOFT = "#eff6ff" # 淡蓝选中底
C_PRIMARY_RING = "#bfdbfe"
C_SUCCESS_BG = "#ecfdf5"
C_SUCCESS_FG = "#059669"
C_DANGER_BG = "#fef2f2"
C_DANGER_FG = "#dc2626"
C_HOVER = "#f8fafc"


class _FluentSlider(tk.Canvas):
    """自绘现代圆角滑块（替代老旧 Win95 风格 tk.Scale）"""

    def __init__(self, master, from_=0.78, to=0.99, value=0.94, width=168, height=26, on_change=None):
        super().__init__(master, width=width, height=height, bg=C_CARD, highlightthickness=0, bd=0, cursor="hand2")
        self._min = float(from_)
        self._max = float(to)
        self._val = max(self._min, min(self._max, float(value)))
        self._track_w = width
        self._track_h = height
        self._on_change = on_change
        self._pad = 10

        self.bind("<ButtonPress-1>", self._set_from_event)
        self.bind("<B1-Motion>", self._set_from_event)
        self._draw()

    @property
    def value(self) -> float:
        return self._val

    def _set_from_event(self, event) -> None:
        usable = max(1, self._track_w - self._pad * 2)
        ratio = max(0.0, min(1.0, (event.x - self._pad) / usable))
        self._val = round(self._min + ratio * (self._max - self._min), 2)
        self._draw()
        if self._on_change:
            self._on_change(self._val)

    def _draw(self) -> None:
        self.delete("all")
        cy = self._track_h // 2
        x0 = self._pad
        x1 = self._track_w - self._pad
        ratio = (self._val - self._min) / max(1e-6, self._max - self._min)
        cx = x0 + ratio * (x1 - x0)

        # 底轨
        self.create_line(x0, cy, x1, cy, fill="#e2e8f0", width=5, capstyle=tk.ROUND)
        # 激活轨
        self.create_line(x0, cy, cx, cy, fill=C_PRIMARY, width=5, capstyle=tk.ROUND)
        # 圆形手柄
        r = 7
        self.create_oval(cx - r, cy - r, cx + r, cy + r, fill="#ffffff", outline=C_PRIMARY, width=2)


class SettingsDialog(tk.Toplevel):
    def __init__(
        self,
        master: tk.Tk,
        cfg: AppConfig,
        translator: KimiTranslator,
        ext_connected_fn: Callable[[], bool],
        on_saved: Callable[[AppConfig], None],
        post_ui: Callable[[Callable[[], None]], None] | None = None,
    ):
        super().__init__(master)
        self.cfg = cfg
        self.translator = translator
        self.ext_connected_fn = ext_connected_fn
        self.on_saved = on_saved
        self._post_ui = post_ui

        self._profiles: list[dict[str, str]] = copy.deepcopy(cfg.api_profiles)
        self._active_id: str = cfg.active_profile_id or "free"
        self._selected_id: str = self._active_id
        self._loading_editor: bool = False
        self._key_shown: bool = False

        self.title("trans · 设置")
        self.resizable(False, False)
        self.attributes("-topmost", True)
        self.configure(bg=C_BG)

        # 替换默认 Tk 羽毛图标为 trans 蓝底「译」图标
        ico_path = get_app_data_dir() / "trans_tray.ico"
        if ico_path.exists():
            try:
                self.iconbitmap(str(ico_path))
            except Exception:
                pass

        self._build_ui()
        self._rebuild_sidebar_list()
        self._load_selected_into_editor()
        self._center_on_screen()

    def _center_on_screen(self) -> None:
        self.update_idletasks()
        w = max(780, self.winfo_reqwidth())
        h = self.winfo_reqheight()
        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        self.geometry(f"{w}x{h}+{max(20, (sw - w) // 2)}+{max(20, (sh - h) // 2)}")

    def _build_ui(self) -> None:
        outer = tk.Frame(self, bg=C_BG, padx=22, pady=18)
        outer.pack(fill=tk.BOTH, expand=True)

        # ========== 顶部极简标题栏 ==========
        header = tk.Frame(outer, bg=C_BG)
        header.pack(fill=tk.X, pady=(0, 14))

        title_left = tk.Frame(header, bg=C_BG)
        title_left.pack(side=tk.LEFT)

        tk.Label(
            title_left,
            text="trans 设置",
            font=("Microsoft YaHei UI", 14, "bold"),
            fg=C_TEXT,
            bg=C_BG,
        ).pack(side=tk.LEFT)

        tk.Label(
            title_left,
            text="翻译引擎 · API 配置 · 覆盖层偏好",
            font=("Microsoft YaHei UI", 9),
            fg=C_MUTED,
            bg=C_BG,
        ).pack(side=tk.LEFT, padx=(10, 0), pady=(4, 0))

        # 右上角状态徽章
        badges = tk.Frame(header, bg=C_BG)
        badges.pack(side=tk.RIGHT)

        ext_ok = self.ext_connected_fn()
        cache_cnt = self.translator.cache.count()

        tk.Label(
            badges,
            text="● 浏览器已联动" if ext_ok else "○ 浏览器未联动",
            font=("Microsoft YaHei UI", 8, "bold"),
            fg=C_SUCCESS_FG if ext_ok else C_TEXT_SUB,
            bg=C_SUCCESS_BG if ext_ok else "#eef2f6",
            padx=9,
            pady=3,
        ).pack(side=tk.LEFT, padx=(0, 6))

        tk.Label(
            badges,
            text=f"本地缓存 {cache_cnt} 条",
            font=("Microsoft YaHei UI", 8),
            fg=C_TEXT_SUB,
            bg="#eef2f6",
            padx=9,
            pady=3,
        ).pack(side=tk.LEFT)

        # ========== 主体双栏卡片 ==========
        body = tk.Frame(outer, bg=C_BG)
        body.pack(fill=tk.BOTH, expand=True)

        # ---- 左侧引擎列表卡片（宽度固定，紧凑不空荡）----
        left_card = tk.Frame(
            body,
            bg=C_CARD,
            width=252,
            highlightbackground=C_BORDER,
            highlightthickness=1,
            padx=12,
            pady=12,
        )
        left_card.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 14))
        left_card.pack_propagate(False)

        tk.Label(
            left_card,
            text="翻译引擎",
            font=("Microsoft YaHei UI", 9, "bold"),
            fg=C_TEXT_SUB,
            bg=C_CARD,
            anchor="w",
        ).pack(fill=tk.X, padx=4, pady=(0, 8))

        # 引擎卡片容器 + 紧贴其下的「+ 添加 API」按钮（绝不隔开大块空白！）
        self.list_container = tk.Frame(left_card, bg=C_CARD)
        self.list_container.pack(fill=tk.X, anchor="n")

        # ---- 右侧配置详情卡片 ----
        right_card = tk.Frame(
            body,
            bg=C_CARD,
            highlightbackground=C_BORDER,
            highlightthickness=1,
            padx=20,
            pady=16,
        )
        right_card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # 右侧顶部操作头：标题 + 「设为当前使用」+「删除」
        right_head = tk.Frame(right_card, bg=C_CARD)
        right_head.pack(fill=tk.X)

        self.lbl_editor_title = tk.Label(
            right_head,
            text="",
            font=("Microsoft YaHei UI", 12, "bold"),
            fg=C_TEXT,
            bg=C_CARD,
            anchor="w",
        )
        self.lbl_editor_title.pack(side=tk.LEFT)

        self.btn_del = tk.Button(
            right_head,
            text="删除",
            font=("Microsoft YaHei UI", 9),
            bg=C_CARD,
            fg=C_DANGER_FG,
            activebackground=C_DANGER_BG,
            activeforeground=C_DANGER_FG,
            relief=tk.FLAT,
            padx=10,
            pady=4,
            cursor="hand2",
            command=self._delete_selected_api,
        )
        self.btn_del.pack(side=tk.RIGHT, padx=(6, 0))

        self.btn_activate = tk.Button(
            right_head,
            text="设为当前使用",
            font=("Microsoft YaHei UI", 9, "bold"),
            bg=C_PRIMARY_SOFT,
            fg=C_PRIMARY,
            activebackground="#dbeafe",
            activeforeground=C_PRIMARY_HOVER,
            relief=tk.FLAT,
            padx=12,
            pady=4,
            cursor="hand2",
            command=self._set_selected_as_active,
        )
        self.btn_activate.pack(side=tk.RIGHT)

        # 细分割线
        tk.Frame(right_card, height=1, bg=C_BORDER_SUB).pack(fill=tk.X, pady=(12, 14))

        # ---- 视图 A：免费免 Key 引擎说明面板 ----
        self.free_panel = tk.Frame(right_card, bg=C_CARD)

        info_box = tk.Frame(
            self.free_panel,
            bg="#f8fafc",
            highlightbackground="#e2e8f0",
            highlightthickness=1,
            padx=16,
            pady=14,
        )
        info_box.pack(fill=tk.X)

        tk.Label(
            info_box,
            text="开箱即用 · 零配置免费并发引擎",
            font=("Microsoft YaHei UI", 10, "bold"),
            fg=C_TEXT,
            bg="#f8fafc",
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 8))

        for line in (
            "1. 优先使用微软 Edge 批量通道（国内直连稳定、单次批量翻译整屏）。",
            "2. 缺失条目自动多线程并发补走 Google Translate 免 Key 通道。",
            "3. 所有译文自动写入本地 SQLite 缓存，已读页面 0ms 瞬出。",
            "4. 当你未填写任何 API Key 时，trans 会自动启用此引擎，不报错不卡顿。",
        ):
            tk.Label(
                info_box,
                text=line,
                font=("Microsoft YaHei UI", 9),
                fg=C_TEXT_SUB,
                bg="#f8fafc",
                anchor="w",
                justify=tk.LEFT,
                wraplength=420,
            ).pack(fill=tk.X, pady=2)

        tk.Label(
            self.free_panel,
            text="如需更地道的长段落 / 学术论文 / 专业术语翻译，点击左侧「+ 添加 API」即可接入大模型。",
            font=("Microsoft YaHei UI", 8),
            fg=C_MUTED,
            bg=C_CARD,
            anchor="w",
        ).pack(fill=tk.X, pady=(12, 0))

        # ---- 视图 B：大模型 API 表单面板 ----
        self.api_form = tk.Frame(right_card, bg=C_CARD)

        # 快速平台预设胶囊标签行（比白底丑陋下拉框清爽十倍！）
        tk.Label(
            self.api_form,
            text="快捷模板（点击自动填充端点与模型）",
            font=("Microsoft YaHei UI", 8),
            fg=C_MUTED,
            bg=C_CARD,
            anchor="w",
        ).pack(fill=tk.X, pady=(0, 6))

        chip_row = tk.Frame(self.api_form, bg=C_CARD)
        chip_row.pack(fill=tk.X, pady=(0, 12))
        quick_presets = [
            ("Kimi", "Kimi (Moonshot)"),
            ("DeepSeek", "DeepSeek"),
            ("OpenAI", "OpenAI"),
            ("Gemini", "Gemini (OpenAI 兼容)"),
            ("硅基流动", "硅基流动 SiliconFlow"),
            ("Ollama", "本地 Ollama (免 Key)"),
        ]
        for short_name, full_label in quick_presets:
            btn = tk.Button(
                chip_row,
                text=short_name,
                font=("Microsoft YaHei UI", 8),
                bg="#f1f5f9",
                fg=C_TEXT_SUB,
                activebackground=C_PRIMARY_SOFT,
                activeforeground=C_PRIMARY,
                relief=tk.FLAT,
                padx=9,
                pady=3,
                cursor="hand2",
                command=lambda lbl=full_label: self._apply_preset(lbl),
            )
            btn.pack(side=tk.LEFT, padx=(0, 6))

        # 竖排现代输入项
        self.var_name = tk.StringVar()
        self.var_key = tk.StringVar()
        self.var_base = tk.StringVar()
        self.var_model = tk.StringVar()

        self.ent_name = self._add_field(self.api_form, "配置名称", self.var_name)

        # API Key + 显示/隐藏按钮
        tk.Label(
            self.api_form,
            text="API Key",
            font=("Microsoft YaHei UI", 9, "bold"),
            fg=C_TEXT_SUB,
            bg=C_CARD,
            anchor="w",
        ).pack(fill=tk.X, pady=(6, 4))
        key_row = tk.Frame(self.api_form, bg=C_CARD)
        key_row.pack(fill=tk.X)
        self.ent_key = self._create_styled_entry(key_row, self.var_key, show="•")
        self.ent_key.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=6)
        self.btn_eye = tk.Button(
            key_row,
            text="显示",
            font=("Microsoft YaHei UI", 8),
            bg="#f1f5f9",
            fg=C_TEXT_SUB,
            activebackground="#e2e8f0",
            relief=tk.FLAT,
            padx=10,
            pady=6,
            cursor="hand2",
            command=self._toggle_key,
        )
        self.btn_eye.pack(side=tk.LEFT, padx=(8, 0))

        self.ent_base = self._add_field(
            self.api_form,
            "API 端点 (Base URL)",
            self.var_base,
            hint="留空自动探测 Kimi 国内/国际端点",
        )
        self.ent_model = self._add_field(
            self.api_form,
            "模型名称 (Model)",
            self.var_model,
            hint="留空自动选最快可用模型",
        )

        for var in (self.var_name, self.var_key, self.var_base, self.var_model):
            var.trace_add("write", lambda *_: self._sync_editor_to_profile())

        # 右侧卡片底部：测试连接行（放在表单下方，层次清晰）
        self.test_footer = tk.Frame(right_card, bg=C_CARD)
        self.test_footer.pack(side=tk.BOTTOM, fill=tk.X, pady=(14, 0))
        tk.Frame(self.test_footer, height=1, bg=C_BORDER_SUB).pack(fill=tk.X, pady=(0, 10))

        test_line = tk.Frame(self.test_footer, bg=C_CARD)
        test_line.pack(fill=tk.X)
        self.btn_test = tk.Button(
            test_line,
            text="测试连通性",
            font=("Microsoft YaHei UI", 9, "bold"),
            bg=C_PRIMARY_SOFT,
            fg=C_PRIMARY,
            activebackground="#dbeafe",
            activeforeground=C_PRIMARY_HOVER,
            relief=tk.FLAT,
            padx=14,
            pady=5,
            cursor="hand2",
            command=self._run_test,
        )
        self.btn_test.pack(side=tk.LEFT)

        self.lbl_test = tk.Label(
            test_line,
            text="",
            font=("Microsoft YaHei UI", 8),
            fg=C_TEXT_SUB,
            bg=C_CARD,
            anchor="w",
            wraplength=310,
            justify=tk.LEFT,
        )
        self.lbl_test.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(10, 0))

        # ========== 通用偏好设置卡片 ==========
        pref_card = tk.Frame(
            outer,
            bg=C_CARD,
            highlightbackground=C_BORDER,
            highlightthickness=1,
            padx=18,
            pady=12,
        )
        pref_card.pack(fill=tk.X, pady=(12, 0))

        pref_row = tk.Frame(pref_card, bg=C_CARD)
        pref_row.pack(fill=tk.X)

        self.var_auto = tk.BooleanVar(value=self.cfg.auto_refresh)
        tk.Checkbutton(
            pref_row,
            text="滚动/切页时自动跟随并重译（按住 Alt 临时透视原英文）",
            variable=self.var_auto,
            bg=C_CARD,
            fg=C_TEXT,
            selectcolor=C_CARD,
            activebackground=C_CARD,
            activeforeground=C_TEXT,
            font=("Microsoft YaHei UI", 9),
            cursor="hand2",
        ).pack(side=tk.LEFT)

        op_box = tk.Frame(pref_row, bg=C_CARD)
        op_box.pack(side=tk.RIGHT)
        tk.Label(op_box, text="遮盖不透明度", font=("Microsoft YaHei UI", 9), fg=C_TEXT_SUB, bg=C_CARD).pack(side=tk.LEFT, padx=(0, 8))
        self.lbl_op_val = tk.Label(
            op_box,
            text=f"{int(round(self.cfg.overlay_opacity * 100))}%",
            font=("Consolas", 9, "bold"),
            fg=C_PRIMARY,
            bg=C_CARD,
            width=4,
        )
        self.slider_op = _FluentSlider(
            op_box,
            from_=0.78,
            to=0.99,
            value=self.cfg.overlay_opacity,
            width=142,
            height=24,
            on_change=lambda v: self.lbl_op_val.config(text=f"{int(round(v * 100))}%"),
        )
        self.slider_op.pack(side=tk.LEFT)
        self.lbl_op_val.pack(side=tk.LEFT, padx=(4, 0))

        pref_row2 = tk.Frame(pref_card, bg=C_CARD)
        pref_row2.pack(fill=tk.X, pady=(6, 0))

        self.var_enabled = tk.BooleanVar(value=bool(self.cfg.enabled))
        tk.Checkbutton(
            pref_row2,
            text="开启翻译总开关（关闭后零后台占用，按 Alt+P 或点悬浮条 ⏻ 可随时重开）",
            variable=self.var_enabled,
            bg=C_CARD,
            fg=C_TEXT,
            selectcolor=C_CARD,
            activebackground=C_CARD,
            activeforeground=C_TEXT,
            font=("Microsoft YaHei UI", 9),
            cursor="hand2",
        ).pack(side=tk.LEFT)

        self.var_autostart = tk.BooleanVar(value=is_autostart_enabled())
        tk.Checkbutton(
            pref_row2,
            text="开机自动启动 trans",
            variable=self.var_autostart,
            bg=C_CARD,
            fg=C_TEXT,
            selectcolor=C_CARD,
            activebackground=C_CARD,
            activeforeground=C_TEXT,
            font=("Microsoft YaHei UI", 9),
            cursor="hand2",
        ).pack(side=tk.RIGHT)

        # ========== 底部快捷键提示 + 主操作按钮 ==========
        footer = tk.Frame(outer, bg=C_BG)
        footer.pack(fill=tk.X, pady=(14, 0))

        sc_wrap = tk.Frame(footer, bg=C_BG)
        sc_wrap.pack(side=tk.LEFT, pady=4)
        for chip in ("Alt+P 开/关", "Alt+T 切三态", "Alt+H 显隐", "Alt+R 刷新", "F2 查词"):
            tk.Label(
                sc_wrap,
                text=chip,
                font=("Microsoft YaHei UI", 8),
                fg=C_TEXT_SUB,
                bg="#e9eef5",
                padx=7,
                pady=3,
            ).pack(side=tk.LEFT, padx=(0, 6))

        tk.Button(
            footer,
            text="保存并应用",
            font=("Microsoft YaHei UI", 9, "bold"),
            bg=C_PRIMARY,
            fg="#ffffff",
            activebackground=C_PRIMARY_HOVER,
            activeforeground="#ffffff",
            relief=tk.FLAT,
            padx=20,
            pady=7,
            cursor="hand2",
            command=self._save,
        ).pack(side=tk.RIGHT)

        tk.Button(
            footer,
            text="取消",
            font=("Microsoft YaHei UI", 9),
            bg=C_CARD,
            fg=C_TEXT_SUB,
            activebackground="#f1f5f9",
            activeforeground=C_TEXT,
            relief=tk.FLAT,
            highlightbackground=C_BORDER,
            highlightthickness=1,
            padx=16,
            pady=6,
            cursor="hand2",
            command=self.destroy,
        ).pack(side=tk.RIGHT, padx=(0, 8))

    def _create_styled_entry(self, parent: tk.Widget, var: tk.StringVar, show: str = "") -> tk.Entry:
        ent = tk.Entry(
            parent,
            textvariable=var,
            show=show,
            font=("Consolas", 9),
            bg=C_INPUT_BG,
            fg=C_TEXT,
            insertbackground=C_PRIMARY,
            relief=tk.FLAT,
            highlightbackground=C_BORDER,
            highlightcolor=C_PRIMARY,
            highlightthickness=1,
        )
        ent.bind("<FocusIn>", lambda _e, w=ent: w.config(bg=C_INPUT_FOCUS))
        ent.bind("<FocusOut>", lambda _e, w=ent: w.config(bg=C_INPUT_BG))
        return ent

    def _add_field(self, parent: tk.Frame, label: str, var: tk.StringVar, hint: str = "") -> tk.Entry:
        top = tk.Frame(parent, bg=C_CARD)
        top.pack(fill=tk.X, pady=(8, 4))
        tk.Label(top, text=label, font=("Microsoft YaHei UI", 9, "bold"), fg=C_TEXT_SUB, bg=C_CARD).pack(side=tk.LEFT)
        if hint:
            tk.Label(top, text=hint, font=("Microsoft YaHei UI", 8), fg=C_MUTED, bg=C_CARD).pack(side=tk.RIGHT)
        ent = self._create_styled_entry(parent, var)
        ent.pack(fill=tk.X, ipady=6)
        return ent

    # ---------- 左侧引擎卡片列表（+ 添加 API 紧贴最后一项下方） ----------

    def _rebuild_sidebar_list(self) -> None:
        for child in self.list_container.winfo_children():
            child.destroy()

        items: list[tuple[str, str, str]] = [
            ("free", "免费免 Key 引擎", "微软 · Google 并发"),
        ]
        for p in self._profiles:
            name = p.get("name") or "未命名 API"
            model = p.get("model") or "自动选择模型"
            has_k = bool(p.get("api_key", "").strip()) or (
                "127.0.0.1" in p.get("base_url", "") or "localhost" in p.get("base_url", "")
            )
            sub = model if has_k else "未填 Key（自动走免费）"
            items.append((p["id"], name, sub))

        for eid, title, subtitle in items:
            selected = eid == self._selected_id
            active = eid == self._active_id
            row_bg = C_PRIMARY_SOFT if selected else C_CARD
            border_col = C_PRIMARY_RING if selected else C_CARD

            row = tk.Frame(
                self.list_container,
                bg=row_bg,
                highlightbackground=border_col,
                highlightthickness=1,
                padx=10,
                pady=8,
                cursor="hand2",
            )
            row.pack(fill=tk.X, pady=(0, 6))

            top = tk.Frame(row, bg=row_bg)
            top.pack(fill=tk.X)

            lbl_t = tk.Label(
                top,
                text=title,
                font=("Microsoft YaHei UI", 9, "bold"),
                fg=C_PRIMARY if selected else C_TEXT,
                bg=row_bg,
                anchor="w",
            )
            lbl_t.pack(side=tk.LEFT, fill=tk.X, expand=True)

            widgets_to_bind = [row, top, lbl_t]
            if active:
                badge = tk.Label(
                    top,
                    text="使用中",
                    font=("Microsoft YaHei UI", 7, "bold"),
                    fg=C_SUCCESS_FG,
                    bg=C_SUCCESS_BG,
                    padx=6,
                    pady=1,
                )
                badge.pack(side=tk.RIGHT)
                widgets_to_bind.append(badge)

            lbl_sub = tk.Label(
                row,
                text=subtitle,
                font=("Microsoft YaHei UI", 8),
                fg=C_TEXT_SUB if selected else C_MUTED,
                bg=row_bg,
                anchor="w",
            )
            lbl_sub.pack(fill=tk.X, pady=(2, 0))
            widgets_to_bind.append(lbl_sub)

            for w in widgets_to_bind:
                w.bind("<Button-1>", lambda _e, target=eid: self._select_item(target))

        # 紧贴列表最后一项正下方的「+ 添加 API」按钮（零空白间距！）
        add_btn = tk.Button(
            self.list_container,
            text="+  添加 API",
            font=("Microsoft YaHei UI", 9, "bold"),
            bg="#f8fafc",
            fg=C_PRIMARY,
            activebackground=C_PRIMARY_SOFT,
            activeforeground=C_PRIMARY_HOVER,
            relief=tk.FLAT,
            highlightbackground="#cbd5e1",
            highlightthickness=1,
            pady=8,
            cursor="hand2",
            command=self._add_new_api,
        )
        add_btn.pack(fill=tk.X, pady=(4, 0))

    def _select_item(self, eid: str) -> None:
        self._sync_editor_to_profile()
        self._selected_id = eid
        self._rebuild_sidebar_list()
        self._load_selected_into_editor()

    def _get_selected_profile_dict(self) -> dict[str, str] | None:
        if self._selected_id == "free":
            return None
        for p in self._profiles:
            if p["id"] == self._selected_id:
                return p
        return None

    def _load_selected_into_editor(self) -> None:
        self._loading_editor = True
        try:
            self.lbl_test.config(text="", fg=C_TEXT_SUB)
            p = self._get_selected_profile_dict()
            if p is None:
                self.lbl_editor_title.config(text="免费免 Key 引擎")
                self.api_form.pack_forget()
                self.free_panel.pack(fill=tk.BOTH, expand=True)
                self.btn_del.pack_forget()
            else:
                self.lbl_editor_title.config(text=p.get("name") or "未命名 API")
                self.free_panel.pack_forget()
                self.api_form.pack(fill=tk.BOTH, expand=True)
                if not self.btn_del.winfo_ismapped():
                    self.btn_del.pack(side=tk.RIGHT, padx=(6, 0))
                self.var_name.set(p.get("name", ""))
                self.var_key.set(p.get("api_key", ""))
                self.var_base.set(p.get("base_url", ""))
                self.var_model.set(p.get("model", ""))

            is_active = self._selected_id == self._active_id
            if is_active:
                self.btn_activate.config(
                    text="✓ 当前使用中",
                    bg=C_SUCCESS_BG,
                    fg=C_SUCCESS_FG,
                    activebackground=C_SUCCESS_BG,
                    activeforeground=C_SUCCESS_FG,
                )
            else:
                self.btn_activate.config(
                    text="设为当前使用",
                    bg=C_PRIMARY_SOFT,
                    fg=C_PRIMARY,
                    activebackground="#dbeafe",
                    activeforeground=C_PRIMARY_HOVER,
                )
        finally:
            self._loading_editor = False

    def _sync_editor_to_profile(self) -> None:
        if self._loading_editor:
            return
        p = self._get_selected_profile_dict()
        if p is None:
            return
        old_name = p.get("name", "")
        old_model = p.get("model", "")
        old_has_k = bool(p.get("api_key", "").strip())
        p["name"] = self.var_name.get().strip() or "未命名 API"
        p["api_key"] = self.var_key.get().strip()
        p["base_url"] = self.var_base.get().strip()
        p["model"] = self.var_model.get().strip()
        self.lbl_editor_title.config(text=p["name"])
        if p["name"] != old_name or p["model"] != old_model or bool(p["api_key"]) != old_has_k:
            self._rebuild_sidebar_list()

    def _apply_preset(self, label: str) -> None:
        for preset in API_PRESETS:
            if preset["label"] == label:
                self.var_name.set(preset["label"])
                self.var_base.set(preset["base_url"])
                self.var_model.set(preset["model"])
                self._sync_editor_to_profile()
                self._rebuild_sidebar_list()
                self.ent_key.focus_set()
                break

    def _add_new_api(self) -> None:
        self._sync_editor_to_profile()
        pid = f"api-{uuid.uuid4().hex[:6]}"
        self._profiles.append(
            {
                "id": pid,
                "name": f"自定义 API {len(self._profiles) + 1}",
                "api_key": "",
                "base_url": "",
                "model": "",
            }
        )
        self._selected_id = pid
        self._active_id = pid
        self._rebuild_sidebar_list()
        self._load_selected_into_editor()
        self.ent_key.focus_set()

    def _delete_selected_api(self) -> None:
        if self._selected_id == "free":
            return
        self._profiles = [p for p in self._profiles if p["id"] != self._selected_id]
        if self._active_id == self._selected_id:
            self._active_id = self._profiles[0]["id"] if self._profiles else "free"
        self._selected_id = self._active_id
        self._rebuild_sidebar_list()
        self._load_selected_into_editor()

    def _set_selected_as_active(self) -> None:
        self._active_id = self._selected_id
        self._rebuild_sidebar_list()
        self._load_selected_into_editor()

    def _toggle_key(self) -> None:
        self._key_shown = not self._key_shown
        self.ent_key.config(show="" if self._key_shown else "•")
        self.btn_eye.config(text="隐藏" if self._key_shown else "显示")

    def _run_test(self) -> None:
        self._sync_editor_to_profile()
        p = self._get_selected_profile_dict()
        prof_obj = (
            ApiProfile(
                id=p["id"],
                name=p["name"],
                api_key=p["api_key"],
                base_url=p["base_url"],
                model=p["model"],
            )
            if p is not None
            else None
        )
        if (
            prof_obj is not None
            and not prof_obj.api_key
            and "127.0.0.1" not in prof_obj.base_url
            and "localhost" not in prof_obj.base_url
        ):
            self.lbl_test.config(text="请先填写 API Key（不填 Key 可直接切免费免 Key 引擎）", fg="#d97706")
            return

        self.lbl_test.config(text="正在测试连通性…", fg="#d97706")
        self.btn_test.config(state=tk.DISABLED)

        def _worker():
            ok, msg = self.translator.test_profile(prof_obj)

            def _done():
                if not self.winfo_exists():
                    return
                self.btn_test.config(state=tk.NORMAL)
                self.lbl_test.config(text=msg, fg=C_SUCCESS_FG if ok else C_DANGER_FG)

            if self._post_ui is not None:
                self._post_ui(_done)
            else:
                try:
                    self.after(0, _done)
                except Exception:
                    pass

        threading.Thread(target=_worker, daemon=True, name="trans-TestAPI").start()

    def _save(self) -> None:
        self._sync_editor_to_profile()
        self.cfg.api_profiles = self._profiles
        self.cfg.active_profile_id = self._active_id
        self.cfg.enabled = bool(self.var_enabled.get())
        self.cfg.auto_refresh = bool(self.var_auto.get())
        self.cfg.overlay_opacity = float(self.slider_op.value)
        set_autostart_enabled(bool(self.var_autostart.get()))
        save_config(self.cfg)
        self.translator.reload_config(self.cfg)
        self.on_saved(self.cfg)
        self.destroy()
