"""
Windows 原生 WinRT 离线 OCR 模块（单线程串行安全版 + 坐标级识别 + 段落智能聚类）
关键稳定性修复：
- 所有 WinRT OcrEngine 创建与 recognize_async 调用严格固定在唯一专用工作线程中串行执行，
  彻底消除多线程并发调用 WinRT COM 对象导致的随机卡死与 C++ 闪退崩溃！
- 保留 recognize(img) -> str 供 F2 截图框选查词使用
- 提供 recognize_blocks(img) -> list[TextBlock] 供全界面覆盖层使用
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import re
from typing import Sequence

from PIL import Image
from winrt.windows.globalization import Language
from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
from winrt.windows.media.ocr import OcrEngine
from winrt.windows.storage.streams import DataWriter


@dataclass
class TextBlock:
    x1: int
    y1: int
    x2: int
    y2: int
    text: str
    kind: str  # "ui" | "paragraph"
    line_height: int
    bg_rgb: tuple[int, int, int] = (255, 255, 255)
    fg_rgb: tuple[int, int, int] = (15, 23, 42)
    is_dark: bool = False
    weight: str = "regular"  # "light" | "regular" | "bold"
    line_step: int = 0       # 多行段落实测行距（0 表示按字号推算）
    translation: str = ""

    @property
    def width(self) -> int:
        return max(1, self.x2 - self.x1)

    @property
    def height(self) -> int:
        return max(1, self.y2 - self.y1)


@dataclass
class _Segment:
    x1: float
    y1: float
    x2: float
    y2: float
    text: str
    line_h: float

    @property
    def width(self) -> float:
        return max(1.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(1.0, self.y2 - self.y1)


def _join_words_text(words) -> str:
    """将一组同行 OcrWord 拼接为自然间距的英文/混合文本"""
    parts: list[str] = []
    prev_rect = None
    for wd in words:
        t = (wd.text or "").strip()
        if not t:
            continue
        r = wd.bounding_rect
        if parts and prev_rect is not None:
            prev_t = parts[-1]
            if re.match(r"^[.,!?;:)\]}%\"']+$", t):
                parts[-1] = prev_t + t
            elif re.match(r"^[(\[{`\"']$", prev_t[-1:]):
                parts[-1] = prev_t + t
            else:
                if re.search(r"[\u4e00-\u9fff]$", prev_t) and re.match(r"^[\u4e00-\u9fff]", t):
                    parts[-1] = prev_t + t
                else:
                    parts.append(t)
        else:
            parts.append(t)
        prev_rect = r
    return " ".join(parts).strip()


def _merge_line_texts(prev: str, nxt: str) -> str:
    """合并段落中相邻两行文本，自动处理跨行英文连字符 (algo- + rithm -> algorithm)"""
    p = prev.rstrip()
    n = nxt.lstrip()
    if p.endswith("-") and len(p) >= 2 and p[-2].isalpha() and n and n[0].islower():
        return p[:-1] + n
    return f"{p} {n}".strip()


def _sample_visual_style(
    img_rgb: Image.Image, x1: int, y1: int, x2: int, y2: int
) -> tuple[tuple[int, int, int], tuple[int, int, int], bool, str]:
    """
    从原图采样文本块的完整视觉特征，让译文字体风格与原界面高度一致：
    1. bg_rgb: 外缘背景色中位数
    2. fg_rgb: 框内原文字笔画像素的真实颜色（保留蓝色链接、灰色副标题、彩色标题等）
    3. is_dark: 背景明暗判断
    4. weight: 通过笔画像素占比自动判断原字体粗细 ("light" / "regular" / "bold")
    """
    w, h = img_rgb.size
    px = img_rgb.load()

    # 1. 采样外缘背景色
    bg_samples: list[tuple[int, int, int]] = []
    top_y = max(0, y1 - 2)
    bot_y = min(h - 1, y2 + 2)
    step_x = max(1, (x2 - x1) // 10)
    for sx in range(max(0, x1), min(w, x2 + 1), step_x):
        bg_samples.append(px[sx, top_y])
        bg_samples.append(px[sx, bot_y])

    left_x = max(0, x1 - 2)
    right_x = min(w - 1, x2 + 2)
    step_y = max(1, (y2 - y1) // 5)
    for sy in range(max(0, y1), min(h, y2 + 1), step_y):
        bg_samples.append(px[left_x, sy])
        bg_samples.append(px[right_x, sy])

    if not bg_samples:
        return (255, 255, 255), (15, 23, 42), False, "regular"

    rs = sorted(c[0] for c in bg_samples)
    gs = sorted(c[1] for c in bg_samples)
    bs = sorted(c[2] for c in bg_samples)
    mid = len(bg_samples) // 2
    bg_rgb = (rs[mid], gs[mid], bs[mid])
    bg_lum = 0.299 * bg_rgb[0] + 0.587 * bg_rgb[1] + 0.114 * bg_rgb[2]
    is_dark = bg_lum < 132

    # 2. 采样框内原文字笔画颜色与粗细（最多采样约 350 个点，耗时 < 0.2ms）
    bw = max(1, x2 - x1)
    bh = max(1, y2 - y1)
    sx_step = max(1, bw // 28)
    sy_step = max(1, bh // 12)
    contrasting: list[tuple[float, tuple[int, int, int]]] = []
    total_pts = 0
    stroke_pts = 0

    for sy in range(max(0, y1), min(h, y2), sy_step):
        for sx in range(max(0, x1), min(w, x2), sx_step):
            c = px[sx, sy]
            total_pts += 1
            dist = abs(c[0] - bg_rgb[0]) + abs(c[1] - bg_rgb[1]) + abs(c[2] - bg_rgb[2])
            if dist >= 72:
                stroke_pts += 1
                contrasting.append((dist, c))

    # 取对比度最高的顶部 35% 像素（即文字核心笔画而非抗锯齿边缘）中位数作为真实字色
    if len(contrasting) >= 4:
        contrasting.sort(key=lambda it: it[0], reverse=True)
        core = [it[1] for it in contrasting[: max(3, len(contrasting) // 3)]]
        fr = sorted(c[0] for c in core)[len(core) // 2]
        fg = sorted(c[1] for c in core)[len(core) // 2]
        fb = sorted(c[2] for c in core)[len(core) // 2]
        fg_rgb = (fr, fg, fb)
        # 最低可读对比度兜底（防止复杂渐变底导致字色太浅看不清）
        fg_lum = 0.299 * fr + 0.587 * fg + 0.114 * fb
        if abs(fg_lum - bg_lum) < 55:
            fg_rgb = (241, 245, 249) if is_dark else (15, 23, 42)
    else:
        fg_rgb = (241, 245, 249) if is_dark else (15, 23, 42)

    # 3. 根据笔画像素覆盖率自动匹配字重 (Bold / Regular / Light)
    stroke_ratio = stroke_pts / max(1, total_pts)
    if stroke_ratio >= 0.32 or (bh >= 28 and stroke_ratio >= 0.24):
        weight = "bold"
    elif stroke_ratio <= 0.09:
        weight = "light"
    else:
        weight = "regular"

    return bg_rgb, fg_rgb, is_dark, weight


class WindowsOcr:
    """线程安全的 WinRT OCR 封装：所有 WinRT 调用都在唯一专用线程中顺序执行"""

    def __init__(self, prefer_langs: Sequence[str] = ("en-US", "en-GB", "zh-Hans-CN")):
        self._prefer_langs = tuple(prefer_langs)
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trans-OCR")
        self._engine = None
        self.lang_tag = "uninitialized"
        # 在专用 OCR 线程内完成初始化，确保创建与调用同线程
        try:
            self._executor.submit(self._init_on_worker).result(timeout=8.0)
        except Exception as e:
            print(f"[trans][OCR] 初始化失败: {e}")

    def _init_on_worker(self) -> None:
        if self._engine is not None:
            return
        available = {
            lang.language_tag.lower(): lang.language_tag
            for lang in OcrEngine.available_recognizer_languages
        }
        for tag in self._prefer_langs:
            matched = available.get(tag.lower())
            if matched:
                eng = OcrEngine.try_create_from_language(Language(matched))
                if eng:
                    self._engine = eng
                    self.lang_tag = matched
                    return
        self._engine = OcrEngine.try_create_from_user_profile_languages()
        self.lang_tag = "profile"

    def _run_raw_on_worker(self, img: Image.Image):
        if self._engine is None:
            self._init_on_worker()
        if self._engine is None:
            return None
        # WinRT SoftwareBitmap 宽高安全上限保护（防止超大跨屏图引发原生内存异常）
        w, h = img.size
        if w <= 0 or h <= 0 or w > 4096 or h > 4096:
            return None
        img_rgba = img.convert("RGBA")
        writer = DataWriter()
        writer.write_bytes(img_rgba.tobytes())
        sb = SoftwareBitmap.create_copy_from_buffer(
            writer.detach_buffer(),
            BitmapPixelFormat.RGBA8,
            img_rgba.width,
            img_rgba.height,
        )
        op = self._engine.recognize_async(sb)
        return op.get()

    def _recognize_text_on_worker(self, img: Image.Image) -> str:
        w, h = img.size
        if w < 2 or h < 2:
            return ""
        work = img
        if h < 36 or w < 100:
            scale = min(4, max(2, int(48 / max(1, h))))
            work = img.resize((w * scale, h * scale), Image.Resampling.LANCZOS)
        res = self._run_raw_on_worker(work)
        return res.text.strip() if res else ""

    def recognize(self, img: Image.Image) -> str:
        """线程安全识别小区域截图，返回纯文本（用于 F2 截图框选查词）"""
        try:
            return self._executor.submit(self._recognize_text_on_worker, img.copy()).result(timeout=8.0)
        except Exception as e:
            print(f"[trans][OCR] recognize 异常: {e}")
            return ""

    def _recognize_blocks_on_worker(self, img: Image.Image) -> list[TextBlock]:
        orig_w, orig_h = img.size
        if orig_w < 30 or orig_h < 20:
            return []

        # 针对 Windows zh-Hans-CN OCR 对中小号英文字体适度放大，显著提升英文识别准确率（防 io->°C / lo->01 错字）
        scale = 1.0
        work_img = img
        max_dim = max(orig_w, orig_h)
        if max_dim > 2400:
            scale = 2000.0 / max_dim
            work_img = img.resize(
                (max(1, int(orig_w * scale)), max(1, int(orig_h * scale))),
                Image.Resampling.BILINEAR,
            )
        elif max_dim <= 1650:
            scale = 1.5
            work_img = img.resize(
                (int(orig_w * scale), int(orig_h * scale)),
                Image.Resampling.LANCZOS,
            )

        res = self._run_raw_on_worker(work_img)
        if not res or not res.lines:
            return []

        segments: list[_Segment] = []
        for line in res.lines:
            words = list(line.words)
            if not words:
                continue
            words.sort(key=lambda w: w.bounding_rect.x)
            heights = [max(4.0, float(w.bounding_rect.height)) for w in words]
            med_h = sorted(heights)[len(heights) // 2]
            gap_threshold = max(med_h * 1.35, 18.0 * scale)

            groups: list[list] = [[words[0]]]
            for wd in words[1:]:
                prev = groups[-1][-1].bounding_rect
                cur = wd.bounding_rect
                gap = float(cur.x) - float(prev.x + prev.width)
                if gap > gap_threshold:
                    groups.append([wd])
                else:
                    groups[-1].append(wd)

            for grp in groups:
                txt = _join_words_text(grp)
                if not txt:
                    continue
                x1 = min(float(w.bounding_rect.x) for w in grp) / scale
                y1 = min(float(w.bounding_rect.y) for w in grp) / scale
                x2 = max(float(w.bounding_rect.x + w.bounding_rect.width) for w in grp) / scale
                y2 = max(float(w.bounding_rect.y + w.bounding_rect.height) for w in grp) / scale
                lh = y2 - y1
                if lh < 6 or (x2 - x1) < 6:
                    continue
                segments.append(_Segment(x1=x1, y1=y1, x2=x2, y2=y2, text=txt, line_h=lh))

        if not segments:
            return []

        segments.sort(key=lambda s: (s.y1, s.x1))
        clusters: list[dict] = []

        for seg in segments:
            best_idx = -1
            best_score = 1e9
            for idx, cl in enumerate(clusters):
                last: _Segment = cl["last"]
                v_gap = seg.y1 - last.y2
                base_h = max(cl["line_h"], seg.line_h, 10.0)
                if v_gap < -base_h * 0.25 or v_gap > base_h * 1.05:
                    continue
                # 严格字号一致性检查（防止大号标题与下方正文段落误合并）
                ratio = seg.line_h / max(1.0, cl["line_h"])
                if ratio < 0.78 or ratio > 1.28:
                    continue
                if v_gap > seg.line_h * 0.88:
                    continue
                last_words = len(last.text.split())
                if last_words <= 2 and last.width < base_h * 8 and not last.text.endswith((",", ";", "-")):
                    continue
                left_diff = abs(seg.x1 - cl["x1"])
                overlap = min(seg.x2, cl["x2"]) - max(seg.x1, cl["x1"])
                min_w = min(seg.width, cl["x2"] - cl["x1"])
                has_overlap = overlap >= min_w * 0.35
                left_aligned = left_diff <= max(36.0, base_h * 2.2)
                if not (left_aligned and has_overlap):
                    continue
                if v_gap > base_h * 0.75 and last.text.endswith((".", "!", "?", ":")):
                    continue
                score = v_gap + left_diff * 0.5
                if score < best_score:
                    best_score = score
                    best_idx = idx

            if best_idx >= 0:
                cl = clusters[best_idx]
                prev_y1 = cl["last"].y1
                cl["line_steps"].append(max(8.0, seg.y1 - prev_y1))
                cl["x1"] = min(cl["x1"], seg.x1)
                cl["y1"] = min(cl["y1"], seg.y1)
                cl["x2"] = max(cl["x2"], seg.x2)
                cl["y2"] = max(cl["y2"], seg.y2)
                cl["text"] = _merge_line_texts(cl["text"], seg.text)
                cl["lines"] += 1
                cl["last"] = seg
            else:
                clusters.append({
                    "x1": seg.x1,
                    "y1": seg.y1,
                    "x2": seg.x2,
                    "y2": seg.y2,
                    "text": seg.text,
                    "line_h": seg.line_h,
                    "line_steps": [],
                    "lines": 1,
                    "last": seg,
                })

        img_rgb = img.convert("RGB")
        blocks: list[TextBlock] = []
        for cl in clusters:
            x1 = max(0, int(round(cl["x1"])))
            y1 = max(0, int(round(cl["y1"])))
            x2 = min(orig_w, int(round(cl["x2"])))
            y2 = min(orig_h, int(round(cl["y2"])))
            txt = cl["text"].strip()
            if not txt or (x2 - x1) < 8 or (y2 - y1) < 8:
                continue

            word_cnt = len(txt.split())
            is_para = cl["lines"] >= 2 or len(txt) > 34 or word_cnt > 5
            kind = "paragraph" if is_para else "ui"
            bg_rgb, fg_rgb, is_dark, weight = _sample_visual_style(img_rgb, x1, y1, x2, y2)
            steps = cl["line_steps"]
            med_step = int(round(sorted(steps)[len(steps) // 2])) if steps else 0

            blocks.append(
                TextBlock(
                    x1=x1,
                    y1=y1,
                    x2=x2,
                    y2=y2,
                    text=txt,
                    kind=kind,
                    line_height=max(10, int(round(cl["line_h"]))),
                    bg_rgb=bg_rgb,
                    fg_rgb=fg_rgb,
                    is_dark=is_dark,
                    weight=weight,
                    line_step=med_step,
                )
            )

        return blocks

    def recognize_blocks(self, img: Image.Image) -> list[TextBlock]:
        """线程安全执行整窗坐标级 OCR"""
        try:
            return self._executor.submit(self._recognize_blocks_on_worker, img.copy()).result(timeout=12.0)
        except Exception as e:
            print(f"[trans][OCR] recognize_blocks 异常: {e}")
            return []

    def close(self) -> None:
        try:
            self._executor.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
