/**
 * 本地词典引擎 - 纯内存查询, 断网可用
 * 数据由 build_dict.py 生成, 3MB 级别, 首次解析约 100-300ms
 */
import type { DictData, DictEntry, LookupResult, RawEntry } from "./types";

const PUNCT_RE = /[.,!?;:"'`()\[\]{}…—–\-]+/g;

export class LocalDict {
  private data: DictData | null = null;
  private loading: Promise<DictData> | null = null;

  /** 异步加载词库 (幂等, 双端各自决定 fetch 来源) */
  async load(url: string): Promise<DictData> {
    if (this.data) return this.data;
    if (this.loading) return this.loading;
    this.loading = fetch(url)
      .then((r) => {
        if (!r.ok) throw new Error(`词库加载失败: HTTP ${r.status}`);
        return r.json() as Promise<DictData>;
      })
      .then((d) => {
        this.data = d;
        return d;
      });
    return this.loading;
  }

  get loaded(): boolean {
    return this.data !== null;
  }

  get count(): number {
    return this.data?.count ?? 0;
  }

  /** 查词: 自动小写化/去标点/词形还原 */
  lookup(rawWord: string): LookupResult | null {
    if (!this.data) return null;
    const original = normalizeWord(rawWord);
    if (!original) return null;

    const direct = this.data.entries[original];
    if (direct) {
      return { original, entry: toEntry(original, direct), lemmatized: false };
    }

    // 词形还原: went -> go, apples -> apple, better -> good
    const base = this.data.lemma[original];
    if (base) {
      const entry = this.data.entries[base];
      if (entry) {
        return { original, entry: toEntry(base, entry), lemmatized: true };
      }
    }
    return null;
  }

  /** 判断选中文本是否为单个英语单词 */
  static isSingleWord(text: string): boolean {
    const t = text.trim();
    return t.length > 0 && t.length <= 40 && /^[A-Za-z][A-Za-z'\- ]*$/.test(t) && !t.includes(" ");
  }
}

function normalizeWord(w: string): string {
  return w.trim().toLowerCase().replace(PUNCT_RE, "");
}

function toEntry(word: string, raw: RawEntry): DictEntry {
  return {
    word,
    phonetic: raw[0] ?? "",
    translation: raw[1] ?? "",
    tag: raw[2] ?? "",
    exchange: raw[3] ?? "",
  };
}

/** 单例: 插件与桌面端各持一份 */
export const localDict = new LocalDict();
