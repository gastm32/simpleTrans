/**
 * 生词本 - 存储适配层
 * 插件端: chrome.storage.local (跨页面持久化)
 * 网页/桌面端: localStorage 兜底
 */
import type { WordRecord, DictEntry } from "./types";

export interface WordbookStorage {
  getAll(): Promise<WordRecord[]>;
  add(entry: DictEntry): Promise<WordRecord>;
  remove(word: string): Promise<void>;
}

const KEY = "snaplex:wordbook";
const MAX = 5000;

function newRecord(entry: DictEntry): WordRecord {
  return {
    word: entry.word,
    phonetic: entry.phonetic,
    translation: entry.translation,
    addedAt: Date.now(),
    review: { reps: 0, interval: 0, ease: 2.5, due: Date.now() },
  };
}

/** chrome.storage 适配 (插件端) */
export class ChromeStorageWordbook implements WordbookStorage {
  async getAll(): Promise<WordRecord[]> {
    const o = await chrome.storage.local.get(KEY);
    return (o[KEY] as WordRecord[]) ?? [];
  }

  async add(entry: DictEntry): Promise<WordRecord> {
    const list = await this.getAll();
    const idx = list.findIndex((r) => r.word === entry.word);
    if (idx >= 0) return list[idx]; // 已存在, 幂等
    const rec = newRecord(entry);
    list.unshift(rec);
    if (list.length > MAX) list.length = MAX;
    await chrome.storage.local.set({ [KEY]: list });
    return rec;
  }

  async remove(word: string): Promise<void> {
    const list = await this.getAll();
    const next = list.filter((r) => r.word !== word);
    await chrome.storage.local.set({ [KEY]: next });
  }
}

/** localStorage 适配 (网页/测试/桌面 WebView) */
export class LocalStorageWordbook implements WordbookStorage {
  async getAll(): Promise<WordRecord[]> {
    try {
      return JSON.parse(localStorage.getItem(KEY) ?? "[]") as WordRecord[];
    } catch {
      return [];
    }
  }

  async add(entry: DictEntry): Promise<WordRecord> {
    const list = await this.getAll();
    if (list.some((r) => r.word === entry.word)) {
      return list.find((r) => r.word === entry.word)!;
    }
    const rec = newRecord(entry);
    list.unshift(rec);
    localStorage.setItem(KEY, JSON.stringify(list.slice(0, MAX)));
    return rec;
  }

  async remove(word: string): Promise<void> {
    const list = await this.getAll();
    localStorage.setItem(KEY, JSON.stringify(list.filter((r) => r.word !== word)));
  }
}

/** 导出为 Anki 可导入的制表符分隔文本 (单词[TAB]释义) */
export function exportAnki(records: WordRecord[]): string {
  return records
    .map((r) => {
      const trans = r.translation.replace(/\n/g, "<br>");
      const ph = r.phonetic ? `[${r.phonetic}]<br>` : "";
      return `${r.word}\t${ph}${trans}`;
    })
    .join("\n");
}

export function exportCsv(records: WordRecord[]): string {
  const esc = (s: string) => `"${s.replace(/"/g, '""').replace(/\n/g, " ")}"`;
  return (
    "word,phonetic,translation,addedAt\n" +
    records.map((r) => `${esc(r.word)},${esc(r.phonetic)},${esc(r.translation)},${r.addedAt}`).join("\n")
  );
}
