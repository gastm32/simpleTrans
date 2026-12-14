/**
 * trans - Background Service Worker
 * 职责:
 * 1. 与桌面端本地桥接建立双向 WebSocket 联动 (ws://127.0.0.1:27391)，同一颗悬浮按钮控制两端三态切换
 * 2. 批量大模型翻译调度：优先复用桌面端 Kimi + SQLite 缓存 (http://127.0.0.1:27392)，桌面未启动时直连 Kimi / Google 兜底
 * 3. 生词本存储 / 设置 / 右键菜单
 */
import {
  MSG,
  ChromeStorageWordbook,
  createEngines,
  KimiEngine,
  googleFreeEngine,
  myMemoryEngine,
  exportAnki,
} from "@snaplex/core";
import type { ExtensionSettings, DictEntry, TranslateEngine, PageMode } from "@snaplex/core";

const SETTINGS_KEY = "snaplex:settings";
const WORDBOOK_KEY = "snaplex:wordbook";
const BRIDGE_WS_URL = "ws://127.0.0.1:27391";
const BRIDGE_HTTP_URL = "http://127.0.0.1:27392";
const KEEPALIVE_ALARM = "snaplex-bridge-keepalive";

const DEFAULT_SETTINGS: ExtensionSettings = {
  enabled: true,
  autoTranslatePhrase: true,
  accent: "us",
  engine: "kimi",
  deeplKey: "",
  kimiKey: "",
  kimiBaseUrl: "",
  kimiModel: "",
  pageMode: "en",
};

const wordbook = new ChromeStorageWordbook();

let currentMode: PageMode = "en";
let bridgeWs: WebSocket | null = null;
let bridgeConnected = false;
let reconnectTimer: ReturnType<typeof setTimeout> | undefined;

/* ---------- 设置 ---------- */

async function getSettings(): Promise<ExtensionSettings> {
  const o = await chrome.storage.local.get(SETTINGS_KEY);
  return { ...DEFAULT_SETTINGS, ...(o[SETTINGS_KEY] as object) };
}

async function setSettings(patch: Partial<ExtensionSettings>): Promise<ExtensionSettings> {
  const cur = await getSettings();
  const next = { ...cur, ...patch };
  await chrome.storage.local.set({ [SETTINGS_KEY]: next });
  return next;
}

/* ---------- 标签页可翻译状态上报（让桌面端知道何时切 DOM、何时自动降级为 OCR 覆盖层） ---------- */

function isTranslatableUrl(url?: string): boolean {
  if (!url) return false;
  if (!/^https?:\/\//i.test(url)) return false;
  // Chrome 内置 PDF 阅读器无法通过 DOM 注入双语，主动告知桌面端用覆盖层接管！
  if (/\.pdf(\?|#|$)/i.test(url)) return false;
  return true;
}

async function reportActiveTabStatus(): Promise<void> {
  if (!bridgeWs || bridgeWs.readyState !== WebSocket.OPEN) return;
  try {
    const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
    const url = tab?.url ?? "";
    const canTranslate = isTranslatableUrl(url);
    bridgeWs.send(JSON.stringify({ type: "TAB_STATUS", canTranslate, url }));
  } catch {
    // 忽略查询异常
  }
}

async function applyModeToTab(tabId: number, mode: PageMode, forceRefresh = false): Promise<void> {
  try {
    await chrome.tabs.sendMessage(tabId, {
      type: MSG.PAGE_MODE_SET,
      mode,
      forceRefresh,
    });
  } catch {
    // 非内容页静默跳过
  }
}

async function applyModeToActiveAndOpenTabs(mode: PageMode, forceRefresh = false): Promise<void> {
  currentMode = mode;
  await setSettings({ pageMode: mode });
  try {
    const tabs = await chrome.tabs.query({ active: true });
    for (const tab of tabs) {
      if (tab.id && isTranslatableUrl(tab.url)) {
        await applyModeToTab(tab.id, mode, forceRefresh);
      }
    }
  } catch {
    // 静默
  }
}

/* ---------- 本地桌面端 WebSocket 桥接 ---------- */

function connectBridge(): void {
  if (bridgeWs && (bridgeWs.readyState === WebSocket.OPEN || bridgeWs.readyState === WebSocket.CONNECTING)) {
    return;
  }
  try {
    const ws = new WebSocket(BRIDGE_WS_URL);
    bridgeWs = ws;

    ws.onopen = () => {
      bridgeConnected = true;
      void reportActiveTabStatus();
    };

    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(String(ev.data)) as {
          type?: string;
          mode?: PageMode;
          forceRefresh?: boolean;
        };
        if ((msg.type === "SET_MODE" || msg.type === "WELCOME") && msg.mode) {
          if (msg.mode === "en" || msg.mode === "bi" || msg.mode === "zh") {
            void applyModeToActiveAndOpenTabs(msg.mode, Boolean(msg.forceRefresh));
          }
        }
      } catch {
        // 忽略非法消息
      }
    };

    ws.onclose = () => {
      bridgeConnected = false;
      bridgeWs = null;
      scheduleReconnect();
    };

    ws.onerror = () => {
      bridgeConnected = false;
      try {
        ws.close();
      } catch {
        // 忽略
      }
    };
  } catch {
    bridgeConnected = false;
    scheduleReconnect();
  }
}

function scheduleReconnect(): void {
  if (reconnectTimer) clearTimeout(reconnectTimer);
  reconnectTimer = setTimeout(() => {
    connectBridge();
  }, 4000);
}

function notifyDesktopMode(mode: PageMode): void {
  if (bridgeWs && bridgeWs.readyState === WebSocket.OPEN) {
    try {
      bridgeWs.send(JSON.stringify({ type: "MODE_SYNC", mode }));
    } catch {
      // 忽略
    }
  }
}

/* ---------- 翻译调度（桌面 Kimi 桥接优先 -> 扩展 Kimi 直连 -> Google 兜底） ---------- */

async function translateBatchViaDesktop(
  texts: string[],
  context: string
): Promise<Record<string, string> | null> {
  try {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 35000);
    const resp = await fetch(`${BRIDGE_HTTP_URL}/translate_batch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ texts, context }),
      signal: ctrl.signal,
    });
    clearTimeout(timer);
    if (!resp.ok) return null;
    const data = (await resp.json()) as { ok?: boolean; translations?: Record<string, string> };
    if (data && data.translations && Object.keys(data.translations).length > 0) {
      return data.translations;
    }
    return null;
  } catch {
    return null;
  }
}

let edgeTokenCache = "";
let edgeTokenExpireAt = 0;

async function translateBatchViaMicrosoftEdge(texts: string[]): Promise<Record<string, string>> {
  const now = Date.now();
  if (!edgeTokenCache || now >= edgeTokenExpireAt) {
    const tr = await fetch("https://edge.microsoft.com/translate/auth");
    if (!tr.ok) throw new Error(`Edge auth HTTP ${tr.status}`);
    edgeTokenCache = (await tr.text()).trim();
    edgeTokenExpireAt = now + 7 * 60 * 1000;
  }
  const url = "https://api-edge.cognitive.microsofttranslator.com/translate?from=en&to=zh-Hans&api-version=3.0";
  const r = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${edgeTokenCache}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify(texts.map((Text) => ({ Text }))),
  });
  if (!r.ok) throw new Error(`Edge translate HTTP ${r.status}`);
  const data = (await r.json()) as { translations?: { text?: string }[] }[];
  const out: Record<string, string> = {};
  if (Array.isArray(data)) {
    for (let i = 0; i < texts.length && i < data.length; i++) {
      const zh = data[i]?.translations?.[0]?.text?.trim();
      if (zh) out[texts[i]] = zh;
    }
  }
  return out;
}

async function translateBatch(
  texts: string[],
  context = "网页内容"
): Promise<{ ok: boolean; translations: Record<string, string>; error?: string }> {
  const clean = Array.from(new Set(texts.map((t) => t.trim()).filter(Boolean)));
  if (!clean.length) return { ok: true, translations: {} };

  // 1. 优先复用桌面端统一引擎（大模型或免费引擎）+ SQLite 缓存
  const viaDesktop = await translateBatchViaDesktop(clean, context);
  if (viaDesktop) {
    return { ok: true, translations: viaDesktop };
  }

  // 2. 桌面未启动时，若插件配置了 Kimi Key 则直连 Kimi
  const s = await getSettings();
  if (s.kimiKey?.trim()) {
    try {
      const kimi = new KimiEngine({
        getKey: () => s.kimiKey,
        getBaseUrl: () => s.kimiBaseUrl,
        getModel: () => s.kimiModel,
      });
      const out = await kimi.translateBatch(clean, context);
      if (Object.keys(out).length > 0) {
        return { ok: true, translations: out };
      }
    } catch (e) {
      console.warn("[trans] 插件直连 Kimi 失败，自动切免费通道:", e);
    }
  }

  // 3. 新用户无 API Key 自动免费兜底：优先微软 Edge 批量通道，缺失项并发补走 Google
  const out: Record<string, string> = {};
  try {
    Object.assign(out, await translateBatchViaMicrosoftEdge(clean));
  } catch {
    // 微软不可用时静默走 Google
  }
  const missing = clean.filter((t) => !out[t]);
  if (missing.length) {
    await Promise.all(
      missing.map(async (src) => {
        try {
          out[src] = await googleFreeEngine.translate(src, "en", "zh");
        } catch {
          // 单条失败忽略
        }
      })
    );
  }
  return { ok: Object.keys(out).length > 0, translations: out };
}

function getSingleEngine(s: ExtensionSettings): TranslateEngine {
  const engines = createEngines(
    () => s.deeplKey,
    {
      getKey: () => s.kimiKey,
      getBaseUrl: () => s.kimiBaseUrl,
      getModel: () => s.kimiModel,
    }
  );
  return engines.get(s.engine) ?? googleFreeEngine;
}

async function translateOne(text: string): Promise<{ ok: boolean; translation?: string; error?: string }> {
  // 优先走桌面 Kimi + 缓存
  const viaDesktop = await translateBatchViaDesktop([text], "网页划词句子");
  if (viaDesktop && viaDesktop[text]) {
    return { ok: true, translation: viaDesktop[text] };
  }

  const s = await getSettings();
  const primary = getSingleEngine(s);
  const fallbacks = [googleFreeEngine, myMemoryEngine].filter((e) => e.id !== primary.id);

  try {
    const out = await primary.translate(text, "en", "zh");
    return { ok: true, translation: out };
  } catch (errPrimary) {
    for (const fb of fallbacks) {
      try {
        const out = await fb.translate(text, "en", "zh");
        return { ok: true, translation: out };
      } catch {
        continue;
      }
    }
    return {
      ok: false,
      error: errPrimary instanceof Error ? errPrimary.message : String(errPrimary),
    };
  }
}

/* ---------- 生命周期 & 标签页监听 ---------- */

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "trans-translate-selection",
      title: "用 trans 翻译「%s」",
      contexts: ["selection"],
    });
  });
  chrome.alarms?.create(KEEPALIVE_ALARM, { periodInMinutes: 1 });
  connectBridge();
});

chrome.runtime.onStartup.addListener(() => {
  chrome.alarms?.create(KEEPALIVE_ALARM, { periodInMinutes: 1 });
  connectBridge();
});

chrome.alarms?.onAlarm.addListener((alarm) => {
  if (alarm.name === KEEPALIVE_ALARM) {
    connectBridge();
    if (bridgeWs && bridgeWs.readyState === WebSocket.OPEN) {
      try {
        bridgeWs.send('{"type":"PING"}');
      } catch {
        // 忽略
      }
    }
  }
});

chrome.tabs.onActivated.addListener(async ({ tabId }) => {
  connectBridge();
  void reportActiveTabStatus();
  if (currentMode !== "en") {
    try {
      const tab = await chrome.tabs.get(tabId);
      if (isTranslatableUrl(tab.url)) {
        await applyModeToTab(tabId, currentMode);
      }
    } catch {
      // 忽略
    }
  }
});

chrome.tabs.onUpdated.addListener((tabId, changeInfo, tab) => {
  if (changeInfo.status === "complete") {
    connectBridge();
    if (tab.active) {
      void reportActiveTabStatus();
    }
    if (currentMode !== "en" && isTranslatableUrl(tab.url)) {
      void applyModeToTab(tabId, currentMode);
    }
  }
});

/* ---------- 消息路由 ---------- */

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  connectBridge();
  (async () => {
    switch (msg?.type) {
      case MSG.TRANSLATE:
        sendResponse(await translateOne(msg.text));
        break;
      case MSG.TRANSLATE_BATCH:
        sendResponse(await translateBatch(msg.texts ?? [], msg.context));
        break;
      case MSG.PAGE_MODE_SET: {
        const mode = msg.mode as PageMode;
        if (mode === "en" || mode === "bi" || mode === "zh") {
          await applyModeToActiveAndOpenTabs(mode, Boolean(msg.forceRefresh));
          if (msg.syncDesktop !== false) {
            notifyDesktopMode(mode);
          }
          sendResponse({ ok: true, mode });
        } else {
          sendResponse({ ok: false, error: "invalid mode" });
        }
        break;
      }
      case MSG.PAGE_MODE_GET: {
        const s = await getSettings();
        currentMode = (s.pageMode as PageMode) ?? currentMode;
        sendResponse({ mode: currentMode, bridgeConnected });
        break;
      }
      case MSG.BRIDGE_STATUS:
        sendResponse({ bridgeConnected, mode: currentMode });
        break;
      case MSG.WORD_GET: {
        const o = await chrome.storage.local.get(WORDBOOK_KEY);
        sendResponse({ records: (o[WORDBOOK_KEY] as object[]) ?? [] });
        break;
      }
      case MSG.WORD_ADD: {
        const entry = msg.entry as DictEntry;
        const rec = await wordbook.add(entry);
        sendResponse({ ok: true, record: rec });
        break;
      }
      case MSG.WORD_REMOVE:
        await wordbook.remove(msg.word);
        sendResponse({ ok: true });
        break;
      case MSG.SETTINGS_GET:
        sendResponse(await getSettings());
        break;
      case MSG.SETTINGS_SET:
        sendResponse(await setSettings(msg.patch));
        break;
      case "snaplex:wordbook:export":
        sendResponse({ text: exportAnki(msg.records) });
        break;
      default:
        sendResponse({ ok: false, error: "unknown message" });
    }
  })();
  return true;
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== "trans-translate-selection" || !tab?.id) return;
  const text = (info.selectionText ?? "").trim();
  if (!text) return;
  const result = await translateOne(text);
  chrome.tabs.sendMessage(tab.id, {
    type: MSG.SHOW_CARD,
    payload: { text, translation: result.translation, error: result.error },
  }).catch(() => undefined);
});

// SW 启动即尝试连接桌面端
void getSettings().then((s) => {
  currentMode = (s.pageMode as PageMode) ?? "en";
  connectBridge();
});
