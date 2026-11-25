#!/usr/bin/env python3
"""
随译 SnapLex 词库构建脚本
========================
输入:
  data/ecdict.csv   - ECDICT 完整词典 (skywind3000, MIT License, ~77万词条)
  data/lemma.en.txt - 词形还原表 (form -> lemma)

输出:
  output/dict.json                    - 精简词库 (供双端加载)
  apps/extension/public/dict.json     - 复制到插件 public 目录

词库格式 (紧凑, 数组值节省体积):
{
  "v": 1,
  "count": N,
  "entries": { "word": ["音标", "中文释义", "考试标签", "词形变化"] },
  "lemma":   { "inflected": "base" }   // 仅保留 base 在词库中的映射
}

筛选策略:
  - 中文释义非空 (英语学习者优先)
  - 满足其一: 带考试标签(zk/gk/cet4/cet6/ky/toefl/ielts/gre)
             或 Collins 星级 >= 1 / Oxford 核心词
             或 BNC/COCA 词频排名 <= FREQ_RANK_LIMIT
  - 上限 MAX_ENTRIES 条, 按词频排序
"""
import csv
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # packages/dict-tools
DATA_DIR = os.path.join(HERE, "data")
OUT_DIR = os.path.join(HERE, "output")
EXT_PUBLIC = os.path.join(HERE, "..", "..", "apps", "extension", "public")

MAX_ENTRIES = 55000          # 词条数上限
FREQ_RANK_LIMIT = 18000      # BNC/COCA 排名阈值 (越小越常用)
TRANS_MAX_CHARS = 180
TRANS_MAX_LINES = 4
DICT_VERSION = 1

WORD_RE = re.compile(r"^[A-Za-z][A-Za-z'\-]{0,29}$")
NET_LINE_RE = re.compile(r"^\[网络\]|^\[医\]|\[词语\]")

# exchange 前缀 -> 含义 (展示用)
EXCHANGE_KEYS = ("p", "d", "i", "3", "r", "t", "s", "0")


def clean_text(raw: str) -> str:
    """清理释义: 去网络释义行、限行数限字数"""
    lines = []
    for ln in (raw or "").split("\n"):
        ln = ln.strip()
        if not ln or NET_LINE_RE.match(ln):
            continue
        lines.append(ln)
        if len(lines) >= TRANS_MAX_LINES:
            break
    s = "\n".join(lines)
    if len(s) > TRANS_MAX_CHARS:
        s = s[: TRANS_MAX_CHARS - 1] + "…"
    return s


def clean_exchange(raw: str) -> str:
    """词形变化: 保留过去式/过去分词/ing/比较级等关键形态, 最多5段"""
    if not raw:
        return ""
    parts = [p for p in raw.split("/") if p.split(":", 1)[0] in EXCHANGE_KEYS][:5]
    return "/".join(parts)


def load_entries():
    """解析 ECDICT, 返回 [(word, phonetic, translation, tag, exchange, rank)]"""
    csv_path = os.path.join(DATA_DIR, "ecdict.csv")
    if not os.path.exists(csv_path):
        print(f"[错误] 找不到 {csv_path}")
        print("请先下载: curl -L -o data/ecdict.csv "
              "https://raw.githubusercontent.com/skywind3000/ECDICT/master/ecdict.csv")
        sys.exit(1)

    rows = []
    total = 0
    with open(csv_path, encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            total += 1
            word = (row.get("word") or "").strip().lower()
            if not WORD_RE.match(word):
                continue
            trans = clean_text(row.get("translation") or "")
            if not trans:
                # 中文释义缺失时, 取英文定义前2行兜底
                trans = clean_text(row.get("definition") or "")
                if not trans:
                    continue
            phonetic = (row.get("phonetic") or "").strip()
            tag = (row.get("tag") or "").strip()
            exchange = clean_exchange(row.get("exchange") or "")
            try:
                bnc = int(row.get("bnc") or 0)
                frq = int(row.get("frq") or 0)
                collins = int(row.get("collins") or 0)
                oxford = int(row.get("oxford") or 0)
            except ValueError:
                bnc = frq = collins = oxford = 0
            rank = min([r for r in (bnc, frq) if r > 0], default=0)

            keep = False
            if tag:
                keep = True
            elif collins >= 1 or oxford >= 1:
                keep = True
            elif rank and rank <= FREQ_RANK_LIMIT:
                keep = True
            if not keep:
                continue
            rows.append((word, phonetic, trans, tag, exchange, rank))
    return rows, total


def build_lemma(entries: dict) -> dict:
    """由 lemma.en.txt 构建 反向词形映射 (inflected -> base), 仅保留 base 在词库中的项"""
    lemma_path = os.path.join(DATA_DIR, "lemma.en.txt")
    if not os.path.exists(lemma_path):
        print(f"[警告] 找不到 {lemma_path}, 跳过词形还原表")
        return {}
    reverse = {}
    with open(lemma_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith(";"):
                continue
            # 格式: "be/4109826 -> is,was,are,were,..."
            m = re.match(r"^([A-Za-z'\-]+)/\d+\s*->\s*(.+)$", line)
            if not m:
                continue
            base = m.group(1).lower()
            if base not in entries:
                continue
            for form in m.group(2).split(","):
                form = form.strip().lower()
                if form and form not in entries:
                    reverse[form] = base
    return reverse


def main():
    print("=" * 56)
    print("随译 SnapLex 词库构建")
    print("=" * 56)

    rows, total = load_entries()
    print(f"[1/4] ECDICT 解析完成: 共 {total} 行, 符合初筛 {len(rows)} 条")

    # 排序: 有词频的靠前 (rank 小 = 常用), 无词频的按字母序
    rows.sort(key=lambda r: (r[5] if r[5] else 999999, r[0]))
    if len(rows) > MAX_ENTRIES:
        rows = rows[:MAX_ENTRIES]
        print(f"[2/4] 按词频截取前 {MAX_ENTRIES} 条")
    else:
        print(f"[2/4] 词条数 {len(rows)} (未触及上限)")

    entries = {}
    for word, phonetic, trans, tag, exchange, _rank in rows:
        # 同词多条 (大小写变体已在 lower 阶段合并, 后写覆盖前写)
        entries[word] = [phonetic, trans, tag, exchange]

    print(f"[3/4] 构建词形还原表 ...")
    lemma = build_lemma(entries)
    print(f"      反向词形映射 {len(lemma)} 条")

    result = {
        "v": DICT_VERSION,
        "count": len(entries),
        "entries": entries,
        "lemma": lemma,
    }

    os.makedirs(OUT_DIR, exist_ok=True)
    out_path = os.path.join(OUT_DIR, "dict.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))
    size_mb = os.path.getsize(out_path) / 1048576

    # 复制到插件 public
    os.makedirs(EXT_PUBLIC, exist_ok=True)
    ext_path = os.path.join(EXT_PUBLIC, "dict.json")
    with open(ext_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, separators=(",", ":"))

    print(f"[4/4] 输出完成:")
    print(f"      {out_path}  ({size_mb:.2f} MB)")
    print(f"      {ext_path}  ({os.path.getsize(ext_path) / 1048576:.2f} MB)")
    print(f"      词条 {len(entries)} / 词形映射 {len(lemma)}")

    # 自检: 几个常见词必须能查到
    for w in ("go", "apple", "technology", "beautiful"):
        assert w in entries, f"自检失败: {w} 不在词库中!"
    assert "went" in lemma and lemma["went"] == "go", "自检失败: went->go 映射缺失!"
    print("      自检通过 (go/apple/technology/beautiful 可查, went→go 还原可用)")


if __name__ == "__main__":
    main()
