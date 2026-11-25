/**
 * 随译 SnapLex - Popup 设置页
 * 开关 / 引擎设置 / 生词本管理 / Anki 导出
 */
import { MSG, exportAnki } from "@snaplex/core";
import type { ExtensionSettings, WordRecord } from "@snaplex/core";

let settings: ExtensionSettings | null = null;
let records: WordRecord[] = [];

const $ = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;

/* ---------- 消息 ---------- */

function send(type: string, payload: object = {}): Promise<any> {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage({ type, ...payload }, (res) => {
      void chrome.runtime.lastError;
      resolve(res);
    });
  });
}

/* ---------- 初始化 ---------- */

async function boot(): Promise<void> {
  settings = await send(MSG.SETTINGS_GET);
  records = (await send(MSG.WORD_GET)).records ?? [];
  renderSettings();
  renderWordbook();
  void updateDictStat();
}

async function updateDictStat(): Promise<void> {
  // popup 页可直接 fetch 扩展内资源, 顺便校验词库可用性
  try {
    const res = await fetch(chrome.runtime.getURL("dict.json"));
    const head = (await res.json()) as { count?: number };
    $("dict-stat").textContent = `离线词库 ${head.count?.toLocaleString() ?? "?"} 词条`;
  } catch {
    $("dict-stat").textContent = "词库不可用";
  }
}

/* ---------- 设置渲染与交互 ---------- */

function renderSettings(): void {
  if (!settings) return;
  bindSwitch($("sw-enabled"), settings.enabled, (v) => save({ enabled: v }));
  bindSwitch($("sw-phrase"), settings.autoTranslatePhrase, (v) => save({ autoTranslatePhrase: v }));
  const accent = $("sel-accent") as HTMLSelectElement;
  accent.value = settings.accent;
  accent.addEventListener("change", () => save({ accent: accent.value as "us" | "uk" }));
  const engine = $("sel-engine") as HTMLSelectElement;
  engine.value = settings.engine;
  engine.addEventListener("change", () => save({ engine: engine.value }));
  const deepl = $("in-deepl") as HTMLInputElement;
  deepl.value = settings.deeplKey ?? "";
  deepl.addEventListener("change", () => save({ deeplKey: deepl.value.trim() }));
}

function bindSwitch(el: HTMLElement, initial: boolean, onChange: (v: boolean) => void): void {
  el.classList.toggle("on", initial);
  el.addEventListener("click", () => {
    const next = !el.classList.contains("on");
    el.classList.toggle("on", next);
    onChange(next);
  });
}

async function save(patch: Partial<ExtensionSettings>): Promise<void> {
  settings = await send(MSG.SETTINGS_SET, { patch });
}

/* ---------- 生词本 ---------- */

function renderWordbook(): void {
  const list = $("wb-list");
  $("wb-count").textContent = records.length ? `· ${records.length} 词` : "";
  if (!records.length) {
    list.innerHTML = '<div class="empty">暂无生词，网页上点 ⭐ 收藏</div>';
    return;
  }
  list.innerHTML = records
    .map(
      (r, i) => `
      <div class="item">
        <span class="w">${esc(r.word)}</span>
        ${r.phonetic ? `<span class="p">/${esc(r.phonetic)}/</span>` : ""}
        <span class="t" title="${esc(r.translation)}">${esc(r.translation.replace(/\n/g, " "))}</span>
        <button class="del" data-i="${i}" title="删除">✕</button>
      </div>`
    )
    .join("");
  list.querySelectorAll<HTMLButtonElement>(".del").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await send(MSG.WORD_REMOVE, { word: records[Number(btn.dataset.i)].word });
      records.splice(Number(btn.dataset.i), 1);
      renderWordbook();
    });
  });
}

$("btn-copy").addEventListener("click", async () => {
  if (!records.length) return;
  await navigator.clipboard.writeText(exportAnki(records));
  flashButton($("btn-copy"), "已复制 ✓");
});

$("btn-export").addEventListener("click", () => {
  if (!records.length) return;
  const blob = new Blob([exportAnki(records)], { type: "text/plain;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `snaplex-wordbook-${new Date().toISOString().slice(0, 10)}.txt`;
  a.click();
  URL.revokeObjectURL(a.href);
});

$("btn-clear").addEventListener("click", async () => {
  if (!records.length) return;
  if (!confirm(`确定清空全部 ${records.length} 个生词？`)) return;
  for (const r of records) await send(MSG.WORD_REMOVE, { word: r.word });
  records = [];
  renderWordbook();
});

function flashButton(btn: HTMLElement, text: string): void {
  const old = btn.textContent;
  btn.textContent = text;
  setTimeout(() => (btn.textContent = old), 1200);
}

function esc(s: string): string {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

boot();
