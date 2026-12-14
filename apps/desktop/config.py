"""
trans 桌面端配置与安全存储
- 支持多套大模型 API 配置（可自由添加/编辑/切换/删除，支持 Kimi、DeepSeek、OpenAI、Gemini、Ollama 等任意 OpenAI 兼容接口）
- 新用户无 API Key 时自动启用「免费免 Key 引擎（微软 Edge / Google 并发 + 本地 SQLite 缓存）」，开箱即用
- 自动兼容旧版 SnapLex 目录配置，平滑迁移 API Key 与翻译缓存
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import uuid
import winreg
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "trans"


def get_launch_command() -> str:
    """获取用于开机自启的静默启动命令（指向 pythonw + main.py）"""
    main_py = (Path(__file__).resolve().parent / "main.py").resolve()
    py_dir = Path(sys.executable).resolve().parent
    pyw = py_dir / "pythonw.exe"
    exe = pyw if pyw.exists() else Path(sys.executable).resolve()
    return f'"{exe}" "{main_py}"'


def is_autostart_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_REG_NAME)
            return bool(str(val).strip())
    except Exception:
        return False


def set_autostart_enabled(enable: bool) -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                winreg.SetValueEx(key, RUN_REG_NAME, 0, winreg.REG_SZ, get_launch_command())
            else:
                try:
                    winreg.DeleteValue(key, RUN_REG_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception as e:
        print(f"[trans] 设置开机自启失败: {e}")
        return False


def get_app_data_dir() -> Path:
    appdata = os.environ.get("APPDATA")
    if appdata:
        p = Path(appdata) / "trans"
        legacy = Path(appdata) / "SnapLex"
    else:
        p = Path.home() / ".trans"
        legacy = Path.home() / ".snaplex"
    p.mkdir(parents=True, exist_ok=True)
    if legacy.exists():
        for fname in ("config.json", "translation_cache.db"):
            src = legacy / fname
            dst = p / fname
            if src.exists() and not dst.exists():
                try:
                    shutil.copy2(src, dst)
                except Exception:
                    pass
    return p


def get_config_path() -> Path:
    return get_app_data_dir() / "config.json"


def get_cache_db_path() -> Path:
    return get_app_data_dir() / "translation_cache.db"


# 常见大模型 API 预设模板（在设置页点“+ 添加 API”时可一键填充）
API_PRESETS: list[dict[str, str]] = [
    {
        "label": "Kimi (Moonshot)",
        "base_url": "",  # 留空自动探测 .cn / .ai
        "model": "",     # 留空自动选择最快可用模型
    },
    {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
    },
    {
        "label": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
    },
    {
        "label": "Gemini (OpenAI 兼容)",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "model": "gemini-2.5-flash",
    },
    {
        "label": "硅基流动 SiliconFlow",
        "base_url": "https://api.siliconflow.cn/v1",
        "model": "Qwen/Qwen2.5-7B-Instruct",
    },
    {
        "label": "本地 Ollama (免 Key)",
        "base_url": "http://127.0.0.1:11434/v1",
        "model": "qwen2.5:7b",
    },
    {
        "label": "自定义 OpenAI 兼容接口",
        "base_url": "",
        "model": "",
    },
]


@dataclass
class ApiProfile:
    id: str
    name: str
    api_key: str = ""
    base_url: str = ""
    model: str = ""


@dataclass
class AppConfig:
    # 多套大模型 API 列表
    api_profiles: list[dict[str, str]] = field(default_factory=list)
    # 当前选中的引擎 ID："" 或 "free" 表示使用免费免 Key 引擎（微软/Google 并发），否则为某条 ApiProfile.id
    active_profile_id: str = "free"
    # 兼容旧字段（仅作迁移与快捷读写）
    api_key: str = ""
    base_url: str = ""
    model: str = ""

    # 总开关：True=开启运行，False=已暂停关闭（0后台扫描消耗，随时一键恢复）
    enabled: bool = True
    # 暂停前使用的翻译模式（重新开启时自动恢复）
    last_active_mode: str = "zh"
    # 默认翻译模式: "en" | "bi" | "zh"
    mode: str = "en"
    # 桌面覆盖层是否自动检测画面变化并刷新
    auto_refresh: bool = True
    # 自动刷新间隔（毫秒）
    refresh_interval_ms: int = 550
    # 桌面端覆盖层不透明度 (0.78 ~ 0.99)
    overlay_opacity: float = 0.94
    # 本地桥接端口 (WebSocket / HTTP)
    ws_port: int = 27391
    http_port: int = 27392
    # 悬浮胶囊上次位置 (None 表示默认右上角)
    pill_x: int | None = None
    pill_y: int | None = None
    # 是否折叠为悬浮圆球
    pill_collapsed: bool = False
    # 启动时是否隐藏悬浮胶囊（仅在系统托盘显示）
    pill_hidden: bool = False

    def get_active_profile(self) -> ApiProfile | None:
        if not self.active_profile_id or self.active_profile_id == "free":
            return None
        for p in self.api_profiles:
            if p.get("id") == self.active_profile_id:
                return ApiProfile(
                    id=p.get("id", ""),
                    name=p.get("name", "未命名 API"),
                    api_key=p.get("api_key", ""),
                    base_url=p.get("base_url", ""),
                    model=p.get("model", ""),
                )
        return None

    def has_usable_llm(self) -> bool:
        prof = self.get_active_profile()
        if not prof:
            return False
        # 本地 Ollama / 局域网接口允许免 Key
        if prof.base_url and ("127.0.0.1" in prof.base_url or "localhost" in prof.base_url):
            return True
        return bool(prof.api_key.strip())

    def active_engine_label(self) -> str:
        prof = self.get_active_profile()
        if prof and self.has_usable_llm():
            m = prof.model or "自动模型"
            return f"{prof.name} ({m})"
        return "免费免Key引擎 (微软/Google)"


def _normalize_profiles(cfg: AppConfig) -> None:
    """兼容旧版单 key 配置，并确保无可用 API 时自动落回免费免 Key 引擎"""
    cleaned: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for p in cfg.api_profiles:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or uuid.uuid4().hex[:8])
        if pid in seen_ids:
            pid = uuid.uuid4().hex[:8]
        seen_ids.add(pid)
        cleaned.append(
            {
                "id": pid,
                "name": str(p.get("name") or "Kimi API"),
                "api_key": str(p.get("api_key") or "").strip(),
                "base_url": str(p.get("base_url") or "").strip(),
                "model": str(p.get("model") or "").strip(),
            }
        )
    cfg.api_profiles = cleaned

    # 迁移旧版本单 api_key 字段
    if not cfg.api_profiles and cfg.api_key.strip():
        pid = "kimi-default"
        cfg.api_profiles.append(
            {
                "id": pid,
                "name": "Kimi (Moonshot)",
                "api_key": cfg.api_key.strip(),
                "base_url": cfg.base_url.strip(),
                "model": cfg.model.strip(),
            }
        )
        cfg.active_profile_id = pid

    # 环境变量兜底（仅在完全没有 API 配置时）
    env_key = (os.environ.get("MOONSHOT_API_KEY") or os.environ.get("KIMI_API_KEY") or "").strip()
    if not cfg.api_profiles and env_key:
        pid = "kimi-env"
        cfg.api_profiles.append(
            {
                "id": pid,
                "name": "Kimi (环境变量)",
                "api_key": env_key,
                "base_url": "",
                "model": "",
            }
        )
        cfg.active_profile_id = pid

    # 校验 active_profile_id：若指向不存在或空 Key，则自动切为免费免 Key 引擎
    if cfg.active_profile_id != "free":
        if not cfg.has_usable_llm():
            cfg.active_profile_id = "free"


def load_config() -> AppConfig:
    cfg = AppConfig()
    local_seed = Path(__file__).resolve().parent / "config.local.json"
    user_path = get_config_path()

    raw: dict[str, Any] = {}
    if local_seed.exists():
        try:
            raw.update(json.loads(local_seed.read_text(encoding="utf-8")))
        except Exception:
            pass
    if user_path.exists():
        try:
            raw.update(json.loads(user_path.read_text(encoding="utf-8")))
        except Exception:
            pass

    for k, v in raw.items():
        if hasattr(cfg, k):
            setattr(cfg, k, v)

    _normalize_profiles(cfg)
    return cfg


def save_config(cfg: AppConfig) -> None:
    _normalize_profiles(cfg)
    # 同步镜像当前活跃配置到旧字段，保持向后兼容
    prof = cfg.get_active_profile()
    if prof:
        cfg.api_key = prof.api_key
        cfg.base_url = prof.base_url
        cfg.model = prof.model
    else:
        cfg.api_key = ""
        cfg.base_url = ""
        cfg.model = ""

    user_path = get_config_path()
    user_path.parent.mkdir(parents=True, exist_ok=True)
    user_path.write_text(
        json.dumps(asdict(cfg), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
