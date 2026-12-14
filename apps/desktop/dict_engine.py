"""
离线词库检索与在线翻译兜底引擎
"""
import json
import os
import re
import sys
import urllib.parse
import urllib.request

PUNCT_STRIP_RE = re.compile(r"^[.,!?;:\"'`()\[\]{}…—–\-]+|[.,!?;:\"'`()\[\]{}…—–\-]+$")
TAG_MAP = {
    "zk": "中考", "gk": "高考", "cet4": "四级", "cet6": "六级", "ky": "考研",
    "toefl": "托福", "ielts": "雅思", "gre": "GRE"
}


class DictEngine:
    def __init__(self, dict_path=None):
        if dict_path is None:
            # 自动探测 dict.json 路径 (支持源码模式与 PyInstaller 打包模式)
            base_dir = getattr(sys, "_MEIPASS", os.path.dirname(__file__))
            candidates = [
                os.path.join(base_dir, "dict.json"),
                os.path.join(os.path.dirname(__file__), "dict.json"),
                os.path.join(os.path.dirname(__file__), "..", "..", "packages", "dict-tools", "output", "dict.json"),
                os.path.join(os.path.dirname(__file__), "..", "extension", "public", "dict.json"),
                os.path.join(os.path.dirname(__file__), "..", "extension", "dist", "dict.json"),
            ]
            for p in candidates:
                if os.path.exists(p):
                    dict_path = p
                    break
        
        self.entries = {}
        self.lemma = {}
        if dict_path and os.path.exists(dict_path):
            try:
                with open(dict_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.entries = data.get("entries", {})
                    self.lemma = data.get("lemma", {})
            except Exception as e:
                print(f"[trans] 词库读取失败: {e}")

    def clean_word(self, raw: str) -> str:
        return PUNCT_STRIP_RE.sub("", raw.strip())

    def is_single_word(self, text: str) -> bool:
        cleaned = self.clean_word(text)
        return bool(re.match(r"^[A-Za-z][A-Za-z'\-]*$", cleaned)) and " " not in cleaned

    def lookup(self, raw: str):
        """查词: 支持大小写归一化、去除首尾标点、变形还原"""
        cleaned = self.clean_word(raw)
        norm = cleaned.lower()
        if not norm:
            return None

        # 1. 直接命中原词
        if norm in self.entries:
            row = self.entries[norm]
            return {
                "word": norm,
                "display": cleaned,
                "phonetic": row[0] if len(row) > 0 else "",
                "translation": row[1] if len(row) > 1 else "",
                "tags": self._parse_tags(row[2] if len(row) > 2 else ""),
                "exchange": row[3] if len(row) > 3 else "",
                "lemmatized": False,
                "base": norm,
            }

        # 2. 词形还原: went -> go, apples -> apple
        if norm in self.lemma:
            base = self.lemma[norm]
            if base in self.entries:
                row = self.entries[base]
                return {
                    "word": norm,
                    "display": cleaned,
                    "phonetic": row[0] if len(row) > 0 else "",
                    "translation": row[1] if len(row) > 1 else "",
                    "tags": self._parse_tags(row[2] if len(row) > 2 else ""),
                    "exchange": row[3] if len(row) > 3 else "",
                    "lemmatized": True,
                    "base": base,
                }

        return None

    def _parse_tags(self, tag_str: str) -> list:
        if not tag_str:
            return []
        tags = []
        for t in tag_str.split():
            if t in TAG_MAP:
                tags.append(TAG_MAP[t])
        return tags

    def translate_online(self, text: str) -> str:
        """在线整句/短语翻译兜底 (Google Translate gtx 免Key通道)"""
        try:
            url = f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=zh-CN&dt=t&q={urllib.parse.quote(text)}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return "".join(part[0] for part in data[0] if part and part[0])
        except Exception as e:
            return f"翻译超时或异常: {e}"
