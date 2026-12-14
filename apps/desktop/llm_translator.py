"""
统一智能翻译引擎（大模型批量翻译 + 微软/Google 免 Key 并发引擎 + SQLite 持久化缓存）
- 新用户或 API Key 为空时：自动使用免费免 Key 引擎（优先微软 Edge 批量通道，失败并发降级 Google）+ SQLite 缓存，开箱即用！
- 已配置任意大模型 API（Kimi / DeepSeek / OpenAI / Gemini / Ollama 等）：使用结构化批量翻译，异常时自动平滑降级到免费通道不卡死
- 支持测试任意单条 API 配置连通性
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import re
import sqlite3
import threading
import time
import urllib.parse
from typing import Iterable, Sequence

import httpx

from config import ApiProfile, AppConfig, get_cache_db_path, save_config


KIMI_CANDIDATE_BASE_URLS = [
    "https://api.moonshot.cn/v1",
    "https://api.moonshot.ai/v1",
]

PREFERRED_MODEL_ORDER = [
    "kimi-k3.1-pro-highspeed",
    "kimi-k3",
    "kimi-k3.1-pro",
    "kimi-k2-turbo-preview",
    "kimi-k2.5",
    "kimi-k2.6",
    "kimi-k2-0905-preview",
    "kimi-k2-0711-preview",
    "moonshot-v1-8k",
    "moonshot-v1-32k",
    "deepseek-chat",
    "gpt-4o-mini",
    "gemini-2.5-flash",
]

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
LATIN_RE = re.compile(r"[A-Za-z]")
ENGLISH_WORD_RE = re.compile(r"\b[A-Za-z]{2,}\b")
ONLY_SYMBOL_NUM_RE = re.compile(r"^[\d\s\W_]+$")
CODE_FILENAME_RE = re.compile(
    r"[.\u00b7·]\s*(?:py|ts|tsx|js|jsx|mjs|cjs|json|css|scss|html|xml|yaml|yml|toml|ini|cfg|bat|cmd|sh|ps1|exe|dll|so|md|txt|csv|db|ico|png|jpg|jpeg|svg|gif|zip|pdf|docx|spec)\b",
    re.IGNORECASE,
)
TIME_AGO_RE = re.compile(r"^\d+\s*(?:s|m|h|d|w|mo|m0|yr|ms|px|kb|mb|gb)%?$", re.IGNORECASE)

SYSTEM_PROMPT = (
    "你是一名专业软件界面本地化与英文文档翻译专家。请将输入的 JSON 数组中每一项英文内容精准、自然地翻译为简体中文。\n"
    "规则：\n"
    "1. 界面按钮、菜单、标签（短词/短语）译文必须极简地道（如 File→文件，Settings→设置，Deploy Changes→部署更改），避免冗长。\n"
    "2. 句子和段落翻译流畅自然，保留代码标识符、快捷键、品牌专有名词（如 Git, Python, API, PDF, VS Code, Chrome）不强行意译。\n"
    "3. 输入文本可能来自屏幕 OCR，若遇到轻微识别断词或形近字符误差（如 overl ay、BiIinguaI、fi | e），请结合上下文自动纠偏后再翻译，切勿直译乱码。\n"
    "4. 严格返回 JSON 对象：{\"translations\": [{\"id\": 0, \"zh\": \"...\"}, ...]}，数组长度与 id 必须与输入完全一致。\n"
    "5. 不要输出任何 Markdown 代码块标记或额外解释，只输出合法 JSON。"
)


def needs_translation(text: str) -> bool:
    """
    严格判断一段文本是否值得送入英译中：
    - 坚决跳过已含中文句子的中英混排（如“将译文样式改为 font-family / font-size”）
    - 坚决跳过文件名、代码标识符、CSS 属性名、路径、版本号、时间戳（如 13m / 3mo / page_translator.ts）
    """
    s = text.strip()
    if not s or len(s) < 2:
        return False
    if ONLY_SYMBOL_NUM_RE.match(s):
        return False
    if TIME_AGO_RE.match(s):
        return False

    cjk_cnt = len(CJK_RE.findall(s))
    latin_cnt = len(LATIN_RE.findall(s))
    if latin_cnt < 2:
        return False

    # 只要出现 4 个以上汉字，或汉字占总有效字数的 18% 以上，即视为中文语境句子，绝不误翻！
    if cjk_cnt >= 4:
        return False
    if cjk_cnt >= 2 and cjk_cnt >= latin_cnt * 0.15:
        return False

    # 跳过 URL / 路径 / 命令
    if re.match(r"^(https?://|www\.|[A-Za-z]:\\|/|~/)", s) and " " not in s:
        return False

    # 跳过纯文件名 / 代码片段（兼容 OCR 将 _ 识别为 —/- 或将 . 识别为 · 的情况）
    if CODE_FILENAME_RE.search(s):
        stripped = CODE_FILENAME_RE.sub("", s)
        stripped = re.sub(r"[A-Za-z0-9_/\-\\—·]+[_/\\—·\-][A-Za-z0-9_/\-\\—·.]*", "", stripped)
        normal_words = [w for w in ENGLISH_WORD_RE.findall(stripped) if len(w) >= 2 and w.upper() not in ("TS", "JS", "PY")]
        if len(normal_words) < 3:
            return False

    # 跳过单独的代码标识符 / CSS 属性（含下划线、斜杠、驼峰或连字符且无正常空格句子）
    if " " not in s:
        if "_" in s or "/" in s or "\\" in s or ":" in s:
            return False
        # 如 font-family / line-height / v0.2.0
        if re.match(r"^v?\d+(\.\d+)+$", s, re.IGNORECASE):
            return False
        if "-" in s and s.islower():
            return False

    # 至少包含一个长度 >= 2 的有效英文单词
    words = ENGLISH_WORD_RE.findall(s)
    if not words:
        return False
    # 若大部分 token 都是含下划线或斜杠的代码片段，跳过
    raw_tokens = s.split()
    code_tokens = sum(1 for tok in raw_tokens if ("_" in tok or "/" in tok or "\\" in tok or CODE_FILENAME_RE.search(tok)))
    if raw_tokens and code_tokens >= len(raw_tokens) * 0.6:
        return False

    return True


def _cache_key(text: str, target_lang: str = "zh") -> str:
    norm = re.sub(r"\s+", " ", text.strip())
    raw = f"{target_lang}::{norm}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class TranslationCache:
    """线程安全的 SQLite 本地翻译缓存"""

    def __init__(self, db_path=None):
        self.db_path = str(db_path or get_cache_db_path())
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        with self._lock:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS translations (
                    k TEXT PRIMARY KEY,
                    src TEXT NOT NULL,
                    zh TEXT NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            self._conn.commit()

    def get_many(self, texts: Sequence[str], target_lang: str = "zh") -> dict[str, str]:
        if not texts:
            return {}
        keys = [_cache_key(t, target_lang) for t in texts]
        key_to_texts: dict[str, list[str]] = {}
        for t, k in zip(texts, keys):
            key_to_texts.setdefault(k, []).append(t)

        unique_keys = list(key_to_texts.keys())
        found: dict[str, str] = {}
        with self._lock:
            for i in range(0, len(unique_keys), 400):
                chunk = unique_keys[i : i + 400]
                placeholders = ",".join("?" for _ in chunk)
                cur = self._conn.execute(
                    f"SELECT k, zh FROM translations WHERE k IN ({placeholders})",
                    chunk,
                )
                for k, zh in cur.fetchall():
                    for orig in key_to_texts.get(k, []):
                        found[orig] = zh
        return found

    def set_many(self, pairs: Iterable[tuple[str, str]], target_lang: str = "zh") -> None:
        now = time.time()
        rows = [
            (_cache_key(src, target_lang), src.strip(), zh.strip(), now)
            for src, zh in pairs
            if src and src.strip() and zh and zh.strip()
        ]
        if not rows:
            return
        with self._lock:
            self._conn.executemany(
                """
                INSERT INTO translations (k, src, zh, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(k) DO UPDATE SET zh=excluded.zh, updated_at=excluded.updated_at
                """,
                rows,
            )
            self._conn.commit()

    def count(self) -> int:
        with self._lock:
            cur = self._conn.execute("SELECT COUNT(*) FROM translations")
            row = cur.fetchone()
            return int(row[0]) if row else 0

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass


class FreeConcurrentEngine:
    """
    免 Key 免费并发翻译引擎：
    1. 优先使用微软 Edge 翻译接口（原生支持数组批量、国内直连稳定、延迟低）
    2. 微软不可用时并发调用 Google Translate gtx 免 Key 通道
    """

    def __init__(self, client: httpx.Client):
        self._client = client
        self._edge_token: str = ""
        self._edge_token_exp: float = 0.0
        self._token_lock = threading.Lock()

    def _get_edge_token(self) -> str:
        now = time.monotonic()
        if self._edge_token and now < self._edge_token_exp:
            return self._edge_token
        with self._token_lock:
            now = time.monotonic()
            if self._edge_token and now < self._edge_token_exp:
                return self._edge_token
            resp = self._client.get(
                "https://edge.microsoft.com/translate/auth",
                headers={
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
                    )
                },
                timeout=8.0,
            )
            if resp.status_code != 200 or not resp.text.strip():
                raise RuntimeError(f"Microsoft Edge auth HTTP {resp.status_code}")
            self._edge_token = resp.text.strip()
            self._edge_token_exp = now + 480.0  # 8 分钟内复用
            return self._edge_token

    def translate_batch_microsoft(self, texts: Sequence[str]) -> dict[str, str]:
        if not texts:
            return {}
        token = self._get_edge_token()
        url = "https://api-edge.cognitive.microsofttranslator.com/translate?from=en&to=zh-Hans&api-version=3.0"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        out: dict[str, str] = {}
        # 微软单批最多 25 条，多批并发请求极快
        chunks = [list(texts[i : i + 25]) for i in range(0, len(texts), 25)]

        def _do_chunk(chunk: list[str]) -> dict[str, str]:
            body = [{"Text": t} for t in chunk]
            resp = self._client.post(url, headers=headers, json=body, timeout=12.0)
            if resp.status_code == 401:
                # 令牌失效立即刷新重试一次
                self._edge_token_exp = 0.0
                fresh_tok = self._get_edge_token()
                resp = self._client.post(
                    url,
                    headers={"Authorization": f"Bearer {fresh_tok}", "Content-Type": "application/json"},
                    json=body,
                    timeout=12.0,
                )
            if resp.status_code != 200:
                raise RuntimeError(f"Microsoft HTTP {resp.status_code}")
            data = resp.json()
            res: dict[str, str] = {}
            if isinstance(data, list):
                for src, item in zip(chunk, data):
                    trans_list = item.get("translations") if isinstance(item, dict) else None
                    if trans_list and isinstance(trans_list, list):
                        zh = str(trans_list[0].get("text") or "").strip()
                        if zh:
                            res[src] = zh
            return res

        if len(chunks) == 1:
            return _do_chunk(chunks[0])

        with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as pool:
            futs = [pool.submit(_do_chunk, c) for c in chunks]
            for f in as_completed(futs):
                out.update(f.result())
        return out

    def translate_one_google(self, text: str) -> str:
        q = urllib.parse.quote(text)
        url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=zh-CN&dt=t&q={q}"
        resp = self._client.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8.0)
        if resp.status_code != 200:
            raise RuntimeError(f"Google HTTP {resp.status_code}")
        data = resp.json()
        if isinstance(data, list) and data and isinstance(data[0], list):
            return "".join(str(part[0]) for part in data[0] if part and part[0]).strip()
        return ""

    def translate_batch_google(self, texts: Sequence[str]) -> dict[str, str]:
        if not texts:
            return {}
        out: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=min(6, len(texts))) as pool:
            fut_map = {pool.submit(self.translate_one_google, t): t for t in texts}
            for fut in as_completed(fut_map):
                src = fut_map[fut]
                try:
                    zh = fut.result()
                    if zh:
                        out[src] = zh
                except Exception:
                    continue
        return out

    def translate_batch(self, texts: Sequence[str]) -> tuple[dict[str, str], str]:
        """先走微软 Edge 批量通道，失败或缺失项并发补走 Google 免费通道"""
        if not texts:
            return {}, ""
        out: dict[str, str] = {}
        err_msgs: list[str] = []

        try:
            out.update(self.translate_batch_microsoft(texts))
        except Exception as e:
            err_msgs.append(f"微软通道: {e}")

        missing = [t for t in texts if t not in out]
        if missing:
            try:
                out.update(self.translate_batch_google(missing))
            except Exception as e:
                err_msgs.append(f"Google通道: {e}")

        return out, ("; ".join(err_msgs) if not out and err_msgs else "")


class KimiTranslator:
    """
    统一翻译调度器（保持类名为 KimiTranslator 以兼容现有调用）：
    - 当用户配置了大模型 API（Kimi/DeepSeek/OpenAI/Gemini/Ollama 等）且为当前激活引擎 -> 走大模型批量翻译，失败自动降级免费通道
    - 当用户是新用户 / API 为空 / 手动选了免费引擎 -> 直接走微软 Edge + Google 免 Key 并发引擎 + SQLite 缓存
    """

    def __init__(self, cfg: AppConfig, cache: TranslationCache | None = None):
        self.cfg = cfg
        self.cache = cache or TranslationCache()
        self._discover_lock = threading.Lock()
        self._resolved_cache: dict[str, tuple[str, str]] = {}  # profile_id -> (base_url, model)
        self._no_reasoning_models: set[str] = set()
        self._last_error: str = ""
        self._last_engine_used: str = ""
        self._client = httpx.Client(
            timeout=httpx.Timeout(connect=10.0, read=45.0, write=15.0, pool=10.0),
            limits=httpx.Limits(max_connections=24, max_keepalive_connections=12),
        )
        self.free_engine = FreeConcurrentEngine(self._client)

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def last_engine_used(self) -> str:
        return self._last_engine_used

    def reload_config(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self._resolved_cache.clear()

    @staticmethod
    def _pick_best_model(model_ids: list[str]) -> str:
        lower_map = {m.lower(): m for m in model_ids}
        for preferred in PREFERRED_MODEL_ORDER:
            if preferred.lower() in lower_map:
                return lower_map[preferred.lower()]
        chat_candidates = [
            m for m in model_ids
            if not any(bad in m.lower() for bad in ("embed", "audio", "whisper", "tts", "ocr", "rerank", "dall"))
        ]
        if chat_candidates:
            for kw in ("highspeed", "turbo", "flash", "mini", "chat", "k3", "k2"):
                for m in chat_candidates:
                    if kw in m.lower():
                        return m
            return chat_candidates[0]
        return model_ids[0] if model_ids else "kimi-k3.1-pro-highspeed"

    def _resolve_profile_endpoint(self, profile: ApiProfile, persist: bool = True) -> tuple[str, str]:
        cached = self._resolved_cache.get(profile.id)
        if cached and (not profile.base_url or cached[0] == profile.base_url.rstrip("/")) and (not profile.model or cached[1] == profile.model):
            return cached

        with self._discover_lock:
            base_custom = profile.base_url.strip().rstrip("/")
            model_custom = profile.model.strip()
            if base_custom and model_custom:
                self._resolved_cache[profile.id] = (base_custom, model_custom)
                return base_custom, model_custom

            api_key = profile.api_key.strip()
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
            candidates = [base_custom] if base_custom else list(KIMI_CANDIDATE_BASE_URLS)

            last_exc: Exception | None = None
            for base in candidates:
                try:
                    resp = self._client.get(f"{base}/models", headers=headers, timeout=10.0)
                    if resp.status_code == 200:
                        data = resp.json()
                        ids = [item["id"] for item in data.get("data", []) if isinstance(item, dict) and item.get("id")]
                        chosen_model = model_custom or self._pick_best_model(ids)
                        self._resolved_cache[profile.id] = (base, chosen_model)
                        if persist:
                            # 回写探测结果到配置，后续免重复探测
                            for p in self.cfg.api_profiles:
                                if p.get("id") == profile.id:
                                    if not p.get("base_url"):
                                        p["base_url"] = base
                                    if not p.get("model"):
                                        p["model"] = chosen_model
                                    break
                            try:
                                save_config(self.cfg)
                            except Exception:
                                pass
                        return base, chosen_model
                    else:
                        last_exc = RuntimeError(f"{base}/models HTTP {resp.status_code}: {resp.text[:140]}")
                except Exception as e:
                    last_exc = e
                    continue

            if base_custom:
                fallback_model = model_custom or "kimi-k3.1-pro-highspeed"
                self._resolved_cache[profile.id] = (base_custom, fallback_model)
                return base_custom, fallback_model

            raise RuntimeError(f"无法连接 API ({last_exc})")

    def _call_llm_batch(self, profile: ApiProfile, items: list[tuple[int, str]], context_hint: str = "", persist: bool = True) -> dict[int, str]:
        base_url, model = self._resolve_profile_endpoint(profile, persist=persist)
        api_key = profile.api_key.strip()
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        payload_list = [{"id": idx, "text": txt} for idx, txt in items]
        user_content = json.dumps(payload_list, ensure_ascii=False)
        if context_hint:
            user_content = f"当前界面场景：{context_hint}\n待翻译列表：\n{user_content}"

        body: dict = {
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        if model not in self._no_reasoning_models and ("k3" in model.lower() or "thinking" in model.lower()):
            body["reasoning_effort"] = "low"

        def _post(req_body: dict) -> httpx.Response:
            return self._client.post(f"{base_url}/chat/completions", headers=headers, json=req_body)

        resp = _post(body)
        if resp.status_code == 400:
            err_txt = resp.text.lower()
            changed = False
            if "reasoning_effort" in err_txt and "reasoning_effort" in body:
                body.pop("reasoning_effort", None)
                self._no_reasoning_models.add(model)
                changed = True
            if "temperature" in err_txt and "temperature" in body:
                body.pop("temperature", None)
                changed = True
            if "response_format" in err_txt and "response_format" in body:
                body.pop("response_format", None)
                changed = True
            if changed:
                resp = _post(body)

        if resp.status_code != 200:
            raise RuntimeError(f"{profile.name} HTTP {resp.status_code}: {resp.text[:200]}")

        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError(f"{profile.name} 返回为空 choices")

        content = (choices[0].get("message") or {}).get("content") or ""
        return self._parse_batch_json(content, items)

    @staticmethod
    def _parse_batch_json(content: str, items: list[tuple[int, str]]) -> dict[int, str]:
        cleaned = content.strip()
        if cleaned.startswith("```"):
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
            cleaned = re.sub(r"\s*```$", "", cleaned)

        parsed = None
        try:
            parsed = json.loads(cleaned)
        except Exception:
            m = re.search(r"(\{[\s\S]*\}|\[[\s\S]*\])", cleaned)
            if m:
                parsed = json.loads(m.group(1))

        result: dict[int, str] = {}
        if isinstance(parsed, dict):
            arr = parsed.get("translations") or parsed.get("items") or parsed.get("data")
            if isinstance(arr, list):
                for entry in arr:
                    if isinstance(entry, dict) and "id" in entry:
                        zh = str(entry.get("zh") or entry.get("translation") or entry.get("text") or "").strip()
                        if zh:
                            result[int(entry["id"])] = zh
        elif isinstance(parsed, list):
            for i, entry in enumerate(parsed):
                if isinstance(entry, dict) and "id" in entry:
                    zh = str(entry.get("zh") or entry.get("translation") or "").strip()
                    if zh:
                        result[int(entry["id"])] = zh
                elif isinstance(entry, str) and i < len(items):
                    result[items[i][0]] = entry.strip()

        return result

    def translate_batch(
        self,
        texts: Sequence[str],
        context_hint: str = "",
        max_batch_items: int = 28,
        max_batch_chars: int = 3200,
    ) -> dict[str, str]:
        """
        统一批量翻译入口：
        1. 先查 SQLite 持久化缓存（命中 0ms 返回）
        2. 若有可用大模型 API 配置 -> 走大模型批量翻译；失败自动无缝降级到免费免 Key 并发通道
        3. 若 API 为空 / 新用户 / 选了免费引擎 -> 直接走微软 Edge + Google 并发通道
        """
        self._last_error = ""
        unique_need: list[str] = []
        seen: set[str] = set()
        for t in texts:
            s = (t or "").strip()
            if not s or s in seen:
                continue
            seen.add(s)
            if needs_translation(s):
                unique_need.append(s)

        if not unique_need:
            return {}

        # 1. 优先命中本地 SQLite 缓存
        result = self.cache.get_many(unique_need)
        missing = [t for t in unique_need if t not in result]
        if not missing:
            self._last_engine_used = "cache"
            return result

        new_pairs: list[tuple[str, str]] = []
        profile = self.cfg.get_active_profile()

        # 2. 若已配置且启用大模型 API，则优先走大模型
        if profile and self.cfg.has_usable_llm():
            batches: list[list[tuple[int, str]]] = []
            cur_batch: list[tuple[int, str]] = []
            cur_chars = 0
            for idx, txt in enumerate(missing):
                if cur_batch and (len(cur_batch) >= max_batch_items or cur_chars + len(txt) > max_batch_chars):
                    batches.append(cur_batch)
                    cur_batch = []
                    cur_chars = 0
                cur_batch.append((idx, txt))
                cur_chars += len(txt)
            if cur_batch:
                batches.append(cur_batch)

            llm_ok_any = False
            for batch in batches:
                try:
                    id_to_zh = self._call_llm_batch(profile, batch, context_hint=context_hint)
                    for idx, orig in batch:
                        zh = id_to_zh.get(idx)
                        if zh:
                            result[orig] = zh
                            new_pairs.append((orig, zh))
                            llm_ok_any = True
                except Exception as e:
                    self._last_error = str(e)
                    print(f"[trans][LLM] {profile.name} 异常，自动尝试免Key免费通道兜底: {e}")

            if llm_ok_any:
                self._last_engine_used = profile.name

            # 若大模型未全部翻出或报错，对剩余条数自动走免 Key 免费通道兜底
            still_missing = [t for t in missing if t not in result]
            if still_missing:
                fb_res, fb_err = self.free_engine.translate_batch(still_missing)
                for orig, zh in fb_res.items():
                    result[orig] = zh
                    new_pairs.append((orig, zh))
                if fb_res:
                    self._last_engine_used = f"{profile.name}+免费兜底" if llm_ok_any else "免费引擎(兜底)"
                    self._last_error = ""
                elif fb_err and not self._last_error:
                    self._last_error = fb_err
        else:
            # 3. 新用户 / API 为空 / 选择免费免 Key 引擎 -> 微软 Edge + Google 并发直通
            free_res, free_err = self.free_engine.translate_batch(missing)
            for orig, zh in free_res.items():
                result[orig] = zh
                new_pairs.append((orig, zh))
            self._last_engine_used = "免费引擎(微软/Google)"
            if free_err and not free_res:
                self._last_error = free_err

        if new_pairs:
            self.cache.set_many(new_pairs)

        return result

    def translate_one(self, text: str, context_hint: str = "") -> str:
        s = (text or "").strip()
        if not s:
            return ""
        res = self.translate_batch([s], context_hint=context_hint)
        if s in res:
            return res[s]
        if self._last_error:
            return f"翻译失败: {self._last_error}"
        return s

    def test_profile(self, profile: ApiProfile | None) -> tuple[bool, str]:
        """测试指定大模型 API 或免费免 Key 引擎的连通性"""
        if profile is None:
            out, err = self.free_engine.translate_batch(["Hello, world!", "Settings"])
            if out:
                sample = " / ".join(f"{k}→{v}" for k, v in out.items())
                return True, f"免费免Key引擎连通成功：{sample}"
            return False, f"免费免Key引擎暂不可用：{err}"

        try:
            self._resolved_cache.pop(profile.id, None)
            base, model = self._resolve_profile_endpoint(profile, persist=False)
            out = self._call_llm_batch(profile, [(0, "Hello, world!")], context_hint="连接测试", persist=False)
            zh = out.get(0, "")
            if zh:
                return True, f"连接成功 ({model} @ {base}) → {zh}"
            return False, "模型已响应但解析结果为空"
        except Exception as e:
            return False, str(e)

    def test_connection(self) -> tuple[bool, str]:
        return self.test_profile(self.cfg.get_active_profile() if self.cfg.has_usable_llm() else None)
