/**
 * trans - Content Script
 * 划词 -> 单词: 本地词典卡片 (音标/释义/标签/变形, 断网可用)
 *         短语句子: 调 background 翻译 -> 译文卡片
 * UI 采用 Shadow DOM, 不污染页面样式
 */
import { localDict, MSG } from "@snaplex/core";
import type { ExtensionSettings, DictEntry, PageMode } from "@snaplex/core";
import { PageTranslator } from "./page_translator";

const HOST_ID = "snaplex-host";
const CARD_WIDTH = 340;
const pageTranslator = new PageTranslator();

const DEFAULT_SETTINGS: ExtensionSettings = {
  enabled: true,
  autoTranslatePhrase: true,
  accent: "us",
  engine: "mymemory",
  deeplKey: "",
};

let settings: ExtensionSettings = DEFAULT_SETTINGS;
let cardEl: HTMLElement | null = null;
let hideTimer: number | undefined;
let lastScrollX = 0;
let lastScrollY = 0;
let currentX = 0;
let currentY = 0;
let isMovedByUser = false;
let isDragging = false;

/* ---------- 初始化 ---------- */

function init(): void {
  if (window.top !== window) return; // 只在顶层页面响应, 避免iframe连环弹卡

  // 1. 同步绑定页面事件，立即生效，无需等待异步网络
  document.addEventListener("mouseup", (e) => { void onMouseUp(e); }, true);
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") hideCard();
  }, true);
  window.addEventListener("scroll", () => {
    if (isDragging) return;
    if (isMovedByUser) return; // 用户主动拖动调整了位置，滚动页面时不自动隐藏
    if (Math.abs(window.scrollY - lastScrollY) > 10 || Math.abs(window.scrollX - lastScrollX) > 10) {
      hideCard();
      lastScrollX = window.scrollX;
      lastScrollY = window.scrollY;
    }
  }, { passive: true });
  window.addEventListener("resize", hideCard, { passive: true });

  // 2. 从本地存储读取用户设置 (content script 直接具备 storage 权限)
  chrome.storage?.local?.get("snaplex:settings").then((o) => {
    if (o && o["snaplex:settings"]) {
      settings = { ...DEFAULT_SETTINGS, ...o["snaplex:settings"] };
    }
  }).catch(() => {});

  chrome.storage?.onChanged?.addListener((changes, area) => {
    if (area === "local" && changes["snaplex:settings"]) {
      settings = { ...settings, ...changes["snaplex:settings"].newValue };
    }
  });

  // 3. 异步预热本地词库
  localDict.load(chrome.runtime.getURL("dict.json")).catch((e) => {
    console.warn("[trans] 词库加载失败:", e);
  });

  // 4. 监听后台消息 (整页三态模式切换 + 右键菜单"用 trans 翻译")
  chrome.runtime.onMessage.addListener((msg, _s, sendResponse) => {
    if (msg?.type === MSG.PAGE_MODE_SET) {
      const mode = msg.mode as PageMode;
      if (mode === "en" || mode === "bi" || mode === "zh") {
        pageTranslator.setMode(mode, Boolean(msg.forceRefresh));
        sendResponse({ ok: true, mode });
      }
      return;
    }
    if (msg?.type === MSG.SHOW_CARD) {
      void (async () => {
        const text = (msg.payload.text || "").trim();
        const cleaned = cleanWord(text);
        if (isSingleWord(cleaned)) {
          if (!localDict.loaded) {
            await localDict.load(chrome.runtime.getURL("dict.json")).catch(() => null);
          }
          const result = localDict.lookup(cleaned);
          if (result) {
            showWordCard(result.entry, { x: Math.max(12, innerWidth / 2 - CARD_WIDTH / 2), y: 100 }, result.lemmatized, cleaned);
            return;
          }
        }
        showTranslateCard(msg.payload.text, msg.payload.translation, msg.payload.error);
      })();
    }
  });

  // 5. 页面打开后同步当前三态模式 (若已在双语/纯中文状态则自动翻译新打开的网页)
  void sendMessage(MSG.PAGE_MODE_GET, {}).then((res: { mode?: PageMode } | undefined) => {
    const mode = res?.mode;
    if (mode === "bi" || mode === "zh") {
      pageTranslator.setMode(mode);
    }
  });
}

init();

/* ---------- 划词入口 ---------- */

const PUNCT_STRIP_RE = /^[.,!?;:"'`()\[\]{}…—–\-]+|[.,!?;:"'`()\[\]{}…—–\-]+$/g;

function cleanWord(text: string): string {
  return text.trim().replace(PUNCT_STRIP_RE, "");
}

async function onMouseUp(e: MouseEvent): Promise<void> {
  // 点在卡片内部: 不视为新查询 (悬浮交互)
  if (cardEl && e.composedPath().includes(cardEl)) return;
  if (!settings?.enabled) return;

  const sel = window.getSelection();
  const rawText = sel?.toString() ?? "";
  const text = rawText.trim();
  if (!text || text.length > 800) { return; }

  let rect: DOMRect | null = null;
  if (sel && sel.rangeCount > 0) {
    const range = sel.getRangeAt(0);
    rect = range.getBoundingClientRect();
    if (!rect || (rect.width === 0 && rect.height === 0)) {
      const rects = range.getClientRects();
      if (rects.length > 0) rect = rects[0];
    }
  }

  const at = rect && (rect.width > 0 || rect.height > 0)
    ? { x: rect.left, y: rect.bottom }
    : { x: Math.max(12, e.clientX - 20), y: e.clientY + 15 };

  const cleaned = cleanWord(text);
  if (isSingleWord(cleaned)) {
    if (!localDict.loaded) {
      await localDict.load(chrome.runtime.getURL("dict.json")).catch(() => null);
    }
    const result = localDict.lookup(cleaned);
    if (result) {
      showWordCard(result.entry, at, result.lemmatized, cleaned);
      return;
    }
    // 本地词库未命中且是单词 -> 走引擎翻译兜底
  }
  if (settings.autoTranslatePhrase || isSingleWord(cleaned)) {
    showTranslateCard(text, undefined, undefined, at);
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
        <span class="drag-handle" title="按住可随意拖拽移动卡片">⠿</span>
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
  enableDragging(root);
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
        <span class="drag-handle" title="按住可随意拖拽移动卡片">⠿</span>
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
  enableDragging(root);
}

/* ---------- 卡片基础设施 ---------- */

let lastPos: { x: number; y: number } | null = null;

function ensureCard(): void {
  if (cardEl) return;
  cardEl = document.createElement("div");
  cardEl.id = HOST_ID;
  cardEl.style.cssText = "position:fixed;left:0;top:0;z-index:2147483647;width:" + CARD_WIDTH + "px;pointer-events:auto;";
  const shadow = cardEl.attachShadow({ mode: "open" });
  shadow.innerHTML = "";
  (document.body || document.documentElement).appendChild(cardEl);
  // 点击卡片外 -> 关闭
  document.addEventListener("mousedown", (e) => {
    if (isDragging) return;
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

function enableDragging(root: ShadowRoot): void {
  const head = root.querySelector(".head") as HTMLElement | null;
  const card = root.querySelector(".card") as HTMLElement | null;
  if (!head || !card) return;

  head.addEventListener("mousedown", (e: MouseEvent) => {
    // 点击操作按钮时不触发拖拽
    const target = e.target as HTMLElement;
    if (target.closest("button") || target.closest(".icon-btn")) return;

    e.preventDefault();
    e.stopPropagation();
    isDragging = true;
    isMovedByUser = true;

    const startMouseX = e.clientX;
    const startMouseY = e.clientY;
    const startCardX = currentX;
    const startCardY = currentY;

    card.style.cursor = "grabbing";
    head.style.cursor = "grabbing";

    const onMouseMove = (ev: MouseEvent) => {
      if (!isDragging || !cardEl) return;
      const dx = ev.clientX - startMouseX;
      const dy = ev.clientY - startMouseY;

      const cardRect = card.getBoundingClientRect();
      const maxX = Math.max(0, window.innerWidth - (cardRect.width || CARD_WIDTH));
      const maxY = Math.max(0, window.innerHeight - (cardRect.height || 200));

      currentX = Math.min(Math.max(0, startCardX + dx), maxX);
      currentY = Math.min(Math.max(0, startCardY + dy), maxY);

      cardEl.style.transform = `translate(${currentX}px, ${currentY}px)`;
    };

    const onMouseUp = () => {
      isDragging = false;
      card.style.cursor = "";
      head.style.cursor = "grab";
      window.removeEventListener("mousemove", onMouseMove, true);
      window.removeEventListener("mouseup", onMouseUp, true);
    };

    window.addEventListener("mousemove", onMouseMove, true);
    window.addEventListener("mouseup", onMouseUp, true);
  });
}

function positionCard(at: { x: number; y: number }): void {
  if (!cardEl) return;
  lastPos = at;
  isMovedByUser = false;
  const margin = 12;
  let x = Math.min(Math.max(at.x, margin), innerWidth - CARD_WIDTH - margin);
  let y = at.y + 10;
  if (y + 220 > innerHeight) y = Math.max(margin, at.y - 230);
  currentX = x;
  currentY = y;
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
  .head { display: flex; align-items: center; gap: 8px; cursor: grab; user-select: none; }
  .head:active { cursor: grabbing; }
  .drag-handle {
    font-size: 14px; color: #94a3b8; line-height: 1; cursor: grab;
    opacity: .6; transition: opacity .15s, color .15s; padding: 2px 2px 2px 0;
  }
  .drag-handle:hover { opacity: 1; color: #2563eb; }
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
