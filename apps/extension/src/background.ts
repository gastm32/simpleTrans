/**
 * 随译 SnapLex - Background Service Worker
 * 职责: 翻译调度(host_permissions 保护跨域) / 生词本存储 / 设置 / 右键菜单
 */
import {
  MSG,
  ChromeStorageWordbook,
  createEngines,
  myMemoryEngine,
  exportAnki,
} from "@snaplex/core";
import type { ExtensionSettings, DictEntry, TranslateEngine } from "@snaplex/core";

const SETTINGS_KEY = "snaplex:settings";
const WORDBOOK_KEY = "snaplex:wordbook";

const DEFAULT_SETTINGS: ExtensionSettings = {
  enabled: true,
  autoTranslatePhrase: true,
  accent: "us",
  engine: "mymemory",
  deeplKey: "",
};

const wordbook = new ChromeStorageWordbook();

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

/* ---------- 翻译 ---------- */

function getEngine(id: string, deeplKey: string): TranslateEngine {
  const engines = createEngines(() => deeplKey);
  return engines.get(id) ?? myMemoryEngine;
}

async function translate(text: string): Promise<{ ok: boolean; translation?: string; error?: string }> {
  const s = await getSettings();
  try {
    const out = await getEngine(s.engine, s.deeplKey).translate(text, "en", "zh");
    return { ok: true, translation: out };
  } catch (e) {
    // 主引擎失败时回退 MyMemory
    if (s.engine !== "mymemory") {
      try {
        const out = await myMemoryEngine.translate(text, "en", "zh");
        return { ok: true, translation: out };
      } catch { /* 继续抛原错误 */ }
    }
    return { ok: false, error: e instanceof Error ? e.message : String(e) };
  }
}

/* ---------- 消息路由 ---------- */

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  (async () => {
    switch (msg?.type) {
      case MSG.TRANSLATE:
        sendResponse(await translate(msg.text));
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
  return true; // 异步 sendResponse
});

/* ---------- 右键菜单: 翻译选中文字 ---------- */

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.removeAll(() => {
    chrome.contextMenus.create({
      id: "snaplex-translate-selection",
      title: "用随译 SnapLex 翻译「%s」",
      contexts: ["selection"],
    });
  });
});

chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== "snaplex-translate-selection" || !tab?.id) return;
  const text = (info.selectionText ?? "").trim();
  if (!text) return;
  const result = await translate(text);
  chrome.tabs.sendMessage(tab.id, {
    type: MSG.SHOW_CARD,
    payload: { text, translation: result.translation, error: result.error },
  }).catch(() => undefined); // 页面无 content script 时静默
});
