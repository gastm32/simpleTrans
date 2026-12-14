/**
 * trans - 网页端整页三态 DOM 翻译引擎 (EN | 双语 | 中)
 * - 零破坏 DOM：只包裹文本节点并追加译文节点，不重写 innerHTML，不破坏 React/Vue 事件与图标
 * - 视口优先：IntersectionObserver 优先翻译当前可见区域，滚动时自动增量续翻
 * - SPA 支持：MutationObserver 自动感知动态加载的段落与弹窗
 * - 三态瞬切：仅切换 <html data-snaplex-mode="en|bi|zh"> 即可 0ms 切换三种视图
 */
import { MSG } from "@snaplex/core";
import type { PageMode } from "@snaplex/core";

const STYLE_ID = "snaplex-page-translator-style";
const SKIP_TAGS = new Set([
  "SCRIPT", "STYLE", "NOSCRIPT", "SVG", "MATH", "CANVAS",
  "CODE", "PRE", "KBD", "SAMP", "VAR",
  "TEXTAREA", "INPUT", "SELECT", "OPTION", "IFRAME", "OBJECT", "EMBED",
]);
const BLOCK_TAGS = new Set([
  "P", "H1", "H2", "H3", "H4", "H5", "H6",
  "LI", "BLOCKQUOTE", "FIGCAPTION", "DT", "DD", "TD", "TH", "SUMMARY",
]);
const INLINE_UI_SELECTOR =
  'button, a, label, [role="button"], [role="menuitem"], [role="tab"], [role="heading"], span, div';

const CJK_RE = /[\u4e00-\u9fff]/g;
const LATIN_RE = /[A-Za-z]/g;

const CODE_FILENAME_RE =
  /\.(?:py|ts|tsx|js|jsx|mjs|cjs|json|css|scss|html|xml|yaml|yml|toml|bat|exe|md|txt|csv|db|ico|png|jpg|svg|zip|pdf)\b/i;

function needsTranslation(text: string): boolean {
  const s = text.trim();
  if (s.length < 2 || s.length > 2500) return false;
  if (/^[\d\s\W_]+$/.test(s)) return false;
  if (/^\d+\s*(?:s|m|h|d|w|mo|yr|ms|px|kb|mb|gb)%?$/i.test(s)) return false;
  const latin = (s.match(LATIN_RE) ?? []).length;
  if (latin < 2) return false;
  const cjk = (s.match(CJK_RE) ?? []).length;
  // 中文语境混排英文术语绝不误翻
  if (cjk >= 4 || (cjk >= 2 && cjk >= latin * 0.15)) return false;
  if (/^(https?:\/\/|www\.)\S+$/i.test(s)) return false;
  if (!s.includes(" ") && (/[_/\\:]/.test(s) || CODE_FILENAME_RE.test(s))) return false;
  return true;
}

interface PendingTarget {
  el: HTMLElement;
  text: string;
  isBlock: boolean;
}

export class PageTranslator {
  private mode: PageMode = "en";
  private io: IntersectionObserver | null = null;
  private mo: MutationObserver | null = null;
  private observed = new WeakSet<HTMLElement>();
  private translated = new WeakSet<HTMLElement>();
  private textToTargets = new Map<string, PendingTarget[]>();
  private queuedTexts = new Set<string>();
  private memCache = new Map<string, string>();
  private flushTimer: number | undefined;
  private moTimer: number | undefined;
  private inFlight = 0;

  constructor() {
    this.ensureStyle();
  }

  getMode(): PageMode {
    return this.mode;
  }

  setMode(mode: PageMode, forceRefresh = false): void {
    this.mode = mode;
    document.documentElement.setAttribute("data-snaplex-mode", mode);

    if (mode === "en") {
      this.stopObservers();
      return;
    }

    if (forceRefresh) {
      this.memCache.clear();
    }

    this.startObservers();
    this.scanRoot(document.body);
  }

  private ensureStyle(): void {
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement("style");
    style.id = STYLE_ID;
    style.textContent = `
      .snaplex-zh-block {
        display: block;
        margin-top: 4px;
        padding: 2px 0 2px 9px;
        border-left: 2.5px solid #3b82f6;
        font-family: inherit;
        font-size: inherit;
        line-height: inherit;
        font-weight: inherit;
        letter-spacing: inherit;
        color: inherit;
        opacity: 0.96;
      }
      .snaplex-zh-inline {
        display: inline;
        margin-left: 5px;
        padding: 0 4px;
        border-radius: 4px;
        background: rgba(59, 130, 246, 0.12);
        font-family: inherit;
        font-size: inherit;
        line-height: inherit;
        font-weight: inherit;
        letter-spacing: inherit;
        color: inherit;
      }
      html[data-snaplex-mode="en"] .snaplex-zh-block,
      html[data-snaplex-mode="en"] .snaplex-zh-inline {
        display: none !important;
      }
      html[data-snaplex-mode="zh"] .snaplex-orig-text {
        display: none !important;
      }
      html[data-snaplex-mode="zh"] .snaplex-zh-block {
        margin-top: 0;
        padding-left: 0;
        border-left: none;
        opacity: 1;
      }
      html[data-snaplex-mode="zh"] .snaplex-zh-inline {
        margin-left: 0;
        padding: 0;
        background: transparent;
        font-size: inherit;
      }
      html[data-snaplex-mode="zh"] [data-snaplex-translated="1"]:hover > .snaplex-orig-text {
        display: inline !important;
        opacity: 0.58;
        font-size: 0.86em;
        margin-right: 6px;
        text-decoration: underline dotted rgba(59, 130, 246, 0.55);
      }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  private startObservers(): void {
    if (!this.io) {
      this.io = new IntersectionObserver(
        (entries) => {
          if (this.mode === "en") return;
          for (const entry of entries) {
            if (!entry.isIntersecting) continue;
            const el = entry.target as HTMLElement;
            this.io?.unobserve(el);
            this.enqueueElement(el);
          }
        },
        { rootMargin: "260px 0px" }
      );
    }
    if (!this.mo) {
      this.mo = new MutationObserver((mutations) => {
        if (this.mode === "en") return;
        let hasNew = false;
        for (const m of mutations) {
          for (const node of m.addedNodes) {
            if (node instanceof HTMLElement && !this.isSnapLexNode(node)) {
              hasNew = true;
              break;
            }
          }
          if (hasNew) break;
        }
        if (hasNew) {
          window.clearTimeout(this.moTimer);
          this.moTimer = window.setTimeout(() => {
            if (this.mode !== "en") this.scanRoot(document.body);
          }, 320);
        }
      });
      this.mo.observe(document.body, { childList: true, subtree: true });
    }
  }

  private stopObservers(): void {
    this.io?.disconnect();
    this.mo?.disconnect();
    this.mo = null;
    window.clearTimeout(this.flushTimer);
    window.clearTimeout(this.moTimer);
  }

  private isSnapLexNode(el: HTMLElement): boolean {
    return (
      el.id === "snaplex-host" ||
      el.classList.contains("snaplex-zh-block") ||
      el.classList.contains("snaplex-zh-inline") ||
      el.classList.contains("snaplex-orig-text") ||
      Boolean(el.closest("#snaplex-host"))
    );
  }

  private isSkippable(el: HTMLElement): boolean {
    if (SKIP_TAGS.has(el.tagName)) return true;
    if (this.isSnapLexNode(el)) return true;
    if (el.isContentEditable) return true;
    if (el.closest("code, pre, svg, [contenteditable='true'], #snaplex-host")) return true;
    return false;
  }

  private hasBlockChildWithText(el: HTMLElement): boolean {
    const children = el.querySelectorAll("p, h1, h2, h3, h4, h5, h6, li, blockquote, td, th, div");
    for (const ch of children) {
      if (ch === el) continue;
      if (ch instanceof HTMLElement && BLOCK_TAGS.has(ch.tagName) && (ch.innerText || "").trim().length > 1) {
        return true;
      }
    }
    return false;
  }

  private extractDirectText(el: HTMLElement): string {
    let acc = "";
    for (const node of el.childNodes) {
      if (node.nodeType === Node.TEXT_NODE) {
        acc += node.textContent ?? "";
      }
    }
    return acc.replace(/\s+/g, " ").trim();
  }

  private scanRoot(root: HTMLElement | null): void {
    if (!root || this.mode === "en") return;

    // 1. 优先扫描正文块级节点（段落/标题/列表/引用/表格单元格）
    const blockEls = root.querySelectorAll<HTMLElement>(
      "p, h1, h2, h3, h4, h5, h6, li, blockquote, figcaption, dt, dd, td, th, summary"
    );
    for (const el of blockEls) {
      if (this.observed.has(el) || this.translated.has(el)) continue;
      if (this.isSkippable(el)) continue;
      if (el.closest('[data-snaplex-translated="1"]')) continue;
      if (this.hasBlockChildWithText(el)) continue;
      const text = (el.innerText || "").replace(/\s+/g, " ").trim();
      if (!needsTranslation(text)) continue;
      this.observed.add(el);
      this.io?.observe(el);
    }

    // 2. 扫描按钮、导航链接、标签等 UI 交互节点
    const uiEls = root.querySelectorAll<HTMLElement>(INLINE_UI_SELECTOR);
    for (const el of uiEls) {
      if (this.observed.has(el) || this.translated.has(el)) continue;
      if (this.isSkippable(el)) continue;
      if (el.closest('[data-snaplex-translated="1"]')) continue;
      if (BLOCK_TAGS.has(el.tagName)) continue;

      // 对于 div / span，仅当其直接拥有文字且没有复杂子块时才作为叶子节点
      if (el.tagName === "DIV" || el.tagName === "SPAN") {
        if (el.children.length > 2) continue;
        const direct = this.extractDirectText(el);
        if (!needsTranslation(direct)) continue;
      } else {
        const text = (el.innerText || "").replace(/\s+/g, " ").trim();
        if (!needsTranslation(text) || text.length > 160) continue;
      }

      // 避免把已观测块元素的子元素重复观测
      let parent = el.parentElement;
      let insideObserved = false;
      while (parent && parent !== document.body) {
        if (this.observed.has(parent) || this.translated.has(parent)) {
          insideObserved = true;
          break;
        }
        parent = parent.parentElement;
      }
      if (insideObserved) continue;

      this.observed.add(el);
      this.io?.observe(el);
    }
  }

  private enqueueElement(el: HTMLElement): void {
    if (this.translated.has(el) || !el.isConnected) return;
    if (el.closest('[data-snaplex-translated="1"]')) return;

    const isBlock = BLOCK_TAGS.has(el.tagName);
    const rawText = isBlock
      ? (el.innerText || "").replace(/\s+/g, " ").trim()
      : (el.tagName === "DIV" || el.tagName === "SPAN"
          ? this.extractDirectText(el)
          : (el.innerText || "").replace(/\s+/g, " ").trim());

    if (!needsTranslation(rawText)) return;

    const cached = this.memCache.get(rawText);
    if (cached) {
      this.applyTranslation(el, rawText, cached, isBlock);
      return;
    }

    const list = this.textToTargets.get(rawText) ?? [];
    list.push({ el, text: rawText, isBlock });
    this.textToTargets.set(rawText, list);
    this.queuedTexts.add(rawText);

    window.clearTimeout(this.flushTimer);
    this.flushTimer = window.setTimeout(() => void this.flushQueue(), 110);
  }

  private async flushQueue(): Promise<void> {
    if (this.mode === "en" || this.queuedTexts.size === 0) return;
    if (this.inFlight >= 3) {
      this.flushTimer = window.setTimeout(() => void this.flushQueue(), 180);
      return;
    }

    const batch: string[] = [];
    let chars = 0;
    for (const txt of this.queuedTexts) {
      if (batch.length >= 24 || (batch.length > 0 && chars + txt.length > 2800)) break;
      batch.push(txt);
      chars += txt.length;
    }
    for (const t of batch) this.queuedTexts.delete(t);
    if (!batch.length) return;

    this.inFlight++;
    try {
      const res = await new Promise<{ ok?: boolean; translations?: Record<string, string> }>((resolve) => {
        chrome.runtime.sendMessage(
          {
            type: MSG.TRANSLATE_BATCH,
            texts: batch,
            context: `网页 ${document.title.slice(0, 40)} (${location.hostname})`,
          },
          (r) => {
            void chrome.runtime.lastError;
            resolve(r ?? {});
          }
        );
      });

      const map = res?.translations ?? {};
      for (const src of batch) {
        const zh = map[src];
        const targets = this.textToTargets.get(src) ?? [];
        this.textToTargets.delete(src);
        if (zh) {
          this.memCache.set(src, zh);
          for (const item of targets) {
            if (item.el.isConnected) {
              this.applyTranslation(item.el, src, zh, item.isBlock);
            }
          }
        }
      }
    } finally {
      this.inFlight--;
      if (this.queuedTexts.size > 0 && this.getMode() !== "en") {
        this.flushTimer = window.setTimeout(() => void this.flushQueue(), 60);
      }
    }
  }

  private applyTranslation(el: HTMLElement, src: string, zh: string, isBlock: boolean): void {
    if (this.translated.has(el)) return;
    this.translated.add(el);
    el.setAttribute("data-snaplex-translated", "1");
    if (!el.title) {
      el.title = `原文：${src}`;
    }

    // 包裹原文的直接文本节点与非图标内联节点，使 "纯中文" 模式可以无损隐藏英文同时保留图标和点击事件
    const origWrapper = document.createElement("span");
    origWrapper.className = "snaplex-orig-text";

    const nodesToMove: ChildNode[] = [];
    for (const child of Array.from(el.childNodes)) {
      if (child.nodeType === Node.TEXT_NODE) {
        if ((child.textContent ?? "").trim().length > 0) {
          nodesToMove.push(child);
        }
      } else if (child instanceof HTMLElement) {
        if (!["SVG", "IMG", "VIDEO", "CANVAS", "INPUT"].includes(child.tagName)) {
          // 如果元素自身内部不含图标，一起放进原文容器，保证纯中文模式下英文链接/粗体不残留
          if (!child.querySelector("svg, img, input, button")) {
            nodesToMove.push(child);
          }
        }
      }
    }

    if (nodesToMove.length > 0) {
      const anchor = nodesToMove[0];
      el.insertBefore(origWrapper, anchor);
      for (const n of nodesToMove) {
        origWrapper.appendChild(n);
      }
    }

    const useBlockStyle = isBlock || src.length > 42;
    const zhEl = document.createElement(useBlockStyle ? "span" : "span");
    zhEl.className = useBlockStyle ? "snaplex-zh-block" : "snaplex-zh-inline";
    zhEl.textContent = zh;
    el.appendChild(zhEl);
  }
}
