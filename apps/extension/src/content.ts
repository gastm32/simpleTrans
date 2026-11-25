/**
 * 随译 SnapLex - Content Script
 * 划词 -> 单词: 本地词典卡片 (音标/释义/标签/变形, 断网可用)
 *         短语句子: 调 background 翻译 -> 译文卡片
 * UI 采用 Shadow DOM, 不污染页面样式
 */
import { localDict, MSG } from "@snaplex/core";
import type { ExtensionSettings, DictEntry } from "@snaplex/core";

const HOST_ID = "snaplex-host";
const CARD_WIDTH = 340;

let settings: ExtensionSettings | null = null;
let cardEl: HTMLElement | null = null;
let hideTimer: number | undefined;

/* ---------- 初始化 ---------- */

async function init(): Promise<void> {
  if (window.top !== window) return; // 只在顶层页面响应, 避免iframe连环弹卡
  settings = await sendMessage(MSG.SETTINGS_GET, {});
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "local" && changes["snaplex:settings"]) {
      settings = { ...(settings as ExtensionSettings), ...changes["snaplex:settings"].newValue };
    }
  });
  try {
    await localDict.load(chrome.runtime.getURL("dict.json"));
  } catch (e) {
    console.warn("[随译] 词库加载失败:", e);
  }
  document.addEventListener("mouseup", onMouseUp, true);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") hideCard();
  }, true);
  window.addEventListener("scroll", hideCard, { passive: true, capture: true });
  window.addEventListener("resize", hideCard, { passive: true });
  chrome.runtime.onMessage.addListener((msg, _s, _resp) => {
    if (msg?.type === MSG.SHOW_CARD) {
      showTranslateCard(msg.payload.text, msg.payload.translation, msg.payload.error);
    }
  });
}

init();

/* ---------- 划词入口 ---------- */

function onMouseUp(e: MouseEvent): void {
  // 点在卡片内部: 不视为新查询 (悬浮交互)
  if (cardEl && e.composedPath().includes(cardEl)) return;
  if (!settings?.enabled) return;

  const sel = window.getSelection();
  const text = sel?.toString().trim() ?? "";
  if (!text || text.length > 800) { return; }

  const range = sel!.getRangeAt(0);
  const rect = range.getBoundingClientRect();
  if (!rect || (rect.width === 0 && rect.height === 0)) return;

  if (isSingleWord(text)) {
    const result = localDict.lookup(text);
    if (result) {
      showWordCard(result.entry, { x: rect.left, y: rect.bottom }, result.lemmatized, text);
      return;
    }
    // 本地词库未命中且是单词 -> 走引擎翻译兜底
  }
  if (settings.autoTranslatePhrase || isSingleWord(text)) {
    showTranslateCard(text, undefined, undefined, { x: rect.left, y: rect.bottom });
  }
}

function isSingleWord(text: string): boolean {
  return /^[A-Za-z][A-Za-z'\-]*$/.test(text);
}

/* ---------- 卡片: 单词 ---------- */

function showWordCard(entry: DictEntry, at: { x: number; y: number }, lemmatized: boolean, original: string): void {
  ensureCard();
  renderWordCard(entry, lemmatized, original);
  positionCard(at);
}

function renderWordCard(entry: DictEntry, lemmatized: boolean, original: string): void {
  if (!cardEl) return;
  const root = cardEl.shadowRoot!;
  const tags = entry.tag
    ? entry.tag
        .split(/\s+/)
        .map(tagLabel)
        .filter(Boolean)
        .map((t) => `<span class="tag">${t}</span>`)
        .join("")
    : "";
  const lemmatizeTip = lemmatized && original.toLowerCase() !== entry.word
    ? `<div class="hint">「${esc(original)}」→ 原形 ${esc(entry.word)}</div>`
    : "";
  root.innerHTML = `
    <style>${CARD_CSS}</style>
    <div class="card word-card">
      <div class="head">
        <span class="word">${esc(entry.word)}</span>
        ${entry.phonetic ? `<span class="phonetic">/${esc(entry.phonetic)}/</span>` : ""}
        <span class="spacer"></span>
        <button class="icon-btn" data-act="sound" title="发音">🔊</button>
        <button class="icon-btn" data-act="add" title="加入生词本">⭐</button>
        <button class="icon-btn" data-act="close" title="关闭">✕</button>
      </div>
      ${tags ? `<div class="tags">${tags}</div>` : ""}
      ${lemmatizeTip}
      <div class="translation">${esc(entry.translation).replace(/\n/g, "<br>")}</div>
      ${entry.exchange ? `<div class="exchange">变形: ${esc(entry.exchange)}</div>` : ""}
    </div>`;
  bindCardActions(entry);
}

/* ---------- 卡片: 翻译 ---------- */

function showTranslateCard(text: string, translation?: string, error?: string, at?: { x: number; y: number }): void {
  ensureCard();
  renderTranslateCard(text, translation, error);
  positionCard(at ?? lastPos ?? { x: innerWidth / 2 - CARD_WIDTH / 2, y: 80 });
  if (translation === undefined && error === undefined) {
    sendMessage(MSG.TRANSLATE, { text }).then((res) => {
      // 仅当卡片仍在展示同一段文本时才更新
      if (cardEl?.dataset.text === text) renderTranslateCard(text, res?.translation, res?.error);
    });
  }
}

function renderTranslateCard(text: string, translation?: string, error?: string): void {
  if (!cardEl) return;
  cardEl.dataset.text = text;
  const root = cardEl.shadowRoot!;
  root.innerHTML = `
    <style>${CARD_CSS}</style>
    <div class="card trans-card">
      <div class="head">
        <span class="head-label">翻译</span>
        <span class="spacer"></span>
        <button class="icon-btn" data-act="close" title="关闭">✕</button>
      </div>
      <div class="source">${esc(text).replace(/\n/g, "<br>")}</div>
      <div class="divider"></div>
      <div class="target ${error ? "error" : ""}">${
        error ? esc(error) : translation ? esc(translation).replace(/\n/g, "<br>") : "翻译中…"
      }</div>
    </div>`;
  const closeBtn = root.querySelector('[data-act="close"]');
  closeBtn?.addEventListener("click", hideCard);
}

/* ---------- 卡片基础设施 ---------- */

let lastPos: { x: number; y: number } | null = null;

function ensureCard(): void {
  if (cardEl) return;
  cardEl = document.createElement("div");
  cardEl.id = HOST_ID;
  cardEl.style.cssText = "position:fixed;left:0;top:0;z-index:2147483647;width:" + CARD_WIDTH + "px;";
  const shadow = cardEl.attachShadow({ mode: "open" });
  shadow.innerHTML = "";
  document.documentElement.appendChild(cardEl);
  // 点击卡片外 -> 关闭
  document.addEventListener("mousedown", (e) => {
    if (cardEl && !e.composedPath().includes(cardEl)) scheduleHide();
  }, true);
}

function bindCardActions(entry: DictEntry): void {
  const root = cardEl!.shadowRoot!;
  root.querySelector('[data-act="close"]')?.addEventListener("click", hideCard);
  root.querySelector('[data-act="sound"]')?.addEventListener("click", () => {
    const u = new SpeechSynthesisUtterance(entry.word);
    u.lang = settings?.accent === "uk" ? "en-GB" : "en-US";
    speechSynthesis.cancel();
    speechSynthesis.speak(u);
  });
  const addBtn = root.querySelector('[data-act="add"]') as HTMLElement | null;
  addBtn?.addEventListener("click", async () => {
    const res = await sendMessage(MSG.WORD_ADD, { entry });
    if (res?.ok) {
      addBtn.textContent = "★";
      addBtn.style.opacity = "1";
      addBtn.title = "已加入生词本";
    }
  });
}

function positionCard(at: { x: number; y: number }): void {
  if (!cardEl) return;
  lastPos = at;
  const margin = 12;
  let x = Math.min(Math.max(at.x, margin), innerWidth - CARD_WIDTH - margin);
  let y = at.y + 10;
  if (y + 220 > innerHeight) y = Math.max(margin, at.y - 230);
  cardEl.style.transform = `translate(${x}px, ${y}px)`;
  cardEl.style.visibility = "visible";
  if (hideTimer) clearTimeout(hideTimer);
}

function scheduleHide(): void {
  // mousedown 在卡片外 -> 延迟隐藏, 给 mouseup 重新查询留时间
  if (hideTimer) clearTimeout(hideTimer);
  hideTimer = window.setTimeout(hideCard, 80);
}

function hideCard(): void {
  if (cardEl) {
    cardEl.style.visibility = "hidden";
    cardEl.shadowRoot!.innerHTML = "";
    cardEl.dataset.text = "";
  }
}

/* ---------- 工具 ---------- */

function sendMessage(type: string, payload: object): Promise<any> {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage({ type, ...payload }, (res) => {
      void chrome.runtime.lastError; // 吞掉 SW 未唤醒等噪音
      resolve(res);
    });
  });
}

function esc(s: string): string {
  return s
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

const TAG_MAP: Record<string, string> = {
  zk: "中考", gk: "高考", cet4: "四级", cet6: "六级", ky: "考研",
  toefl: "托福", ielts: "雅思", gre: "GRE",
};

function tagLabel(t: string): string {
  return TAG_MAP[t] ?? "";
}

/* ---------- 卡片样式 ---------- */

const CARD_CSS = `
  :host { all: initial; font-family: -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif; }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  .card {
    background: #ffffff; border: 1px solid #e2e8f0; border-radius: 12px;
    box-shadow: 0 8px 30px rgba(15, 23, 42, .14);
    padding: 12px 14px; color: #0f172a; font-size: 14px; line-height: 1.55;
    animation: pop .12s ease-out;
  }
  @keyframes pop { from { opacity: 0; transform: translateY(4px); } to { opacity: 1; } }
  .head { display: flex; align-items: center; gap: 8px; }
  .word { font-size: 18px; font-weight: 700; color: #1e3a8a; }
  .head-label { font-size: 12px; color: #64748b; font-weight: 600; letter-spacing: .1em; }
  .phonetic { font-size: 13px; color: #0e7490; }
  .spacer { flex: 1; }
  .icon-btn {
    border: none; background: transparent; cursor: pointer; font-size: 14px;
    padding: 2px 5px; border-radius: 6px; opacity: .75;
  }
  .icon-btn:hover { background: #f1f5f9; opacity: 1; }
  .tags { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 6px; }
  .tag {
    font-size: 11px; color: #2563eb; background: #eff6ff;
    border: 1px solid #bfdbfe; border-radius: 4px; padding: 0 5px;
  }
  .hint { font-size: 12px; color: #94a3b8; margin-top: 5px; }
  .translation { margin-top: 8px; font-size: 13.5px; }
  .exchange { margin-top: 8px; font-size: 12px; color: #94a3b8; }
  .source { font-size: 12.5px; color: #64748b; margin-top: 6px;
    max-height: 54px; overflow: hidden; }
  .divider { height: 1px; background: #e2e8f0; margin: 8px 0; }
  .target { font-size: 14px; min-height: 20px; }
  .target.error { color: #dc2626; font-size: 12.5px; }
`;
