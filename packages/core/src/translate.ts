/**
 * 翻译引擎抽象层
 * - MyMemory: 免 Key 开箱即用 (每日限额, 适合生词/短句)
 * - DeepL: 官方 Free 档, 质量最佳, 需注册 Key (settings 中填写)
 * 统一由插件 background / 桌面主进程调用 (扩展页 fetch 受 host_permissions 保护)
 */
import type { TranslateEngine } from "./types";

export class MyMemoryEngine implements TranslateEngine {
  readonly id = "mymemory";
  readonly name = "MyMemory (免Key)";
  readonly free = true;

  async translate(text: string, from: string, to: string): Promise<string> {
    const url =
      `https://api.mymemory.translated.net/get?q=${encodeURIComponent(text)}` +
      `&langpair=${from}|${to}`;
    const r = await fetch(url);
    if (!r.ok) throw new Error(`MyMemory HTTP ${r.status}`);
    const data = (await r.json()) as {
      responseData?: { translatedText?: string };
      responseStatus?: number | string;
    };
    const out = data.responseData?.translatedText;
    if (!out || data.responseStatus !== 200) {
      throw new Error("MyMemory 返回异常 (可能超出每日免费额度)");
    }
    return decodeEntities(out);
  }
}

export class DeepLEngine implements TranslateEngine {
  readonly id = "deepl";
  readonly name = "DeepL (需Key)";
  readonly free = false;

  constructor(private getKey: () => string | undefined) {}

  async translate(text: string, _from: string, to: string): Promise<string> {
    const key = this.getKey();
    if (!key) throw new Error("未配置 DeepL API Key");
    // Free Key 以 ":fx" 结尾, 端点不同; Pro Key 直接用主端点
    const isFree = key.endsWith(":fx");
    const host = isFree ? "https://api-free.deepl.com" : "https://api.deepl.com";
    const r = await fetch(`${host}/v2/translate`, {
      method: "POST",
      headers: {
        Authorization: `DeepL-Auth-Key ${key}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        text: [text],
        target_lang: to === "zh" ? "ZH" : to.toUpperCase(),
      }),
    });
    if (!r.ok) throw new Error(`DeepL HTTP ${r.status}`);
    const data = (await r.json()) as { translations?: { text: string }[] };
    return data.translations?.[0]?.text ?? "";
  }
}

function decodeEntities(s: string): string {
  return s
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

export const myMemoryEngine = new MyMemoryEngine();

/** 引擎注册表 (background 持有; 设置中保存 engine id + key) */
export function createEngines(getDeeplKey: () => string | undefined): Map<string, TranslateEngine> {
  return new Map<string, TranslateEngine>([
    ["mymemory", myMemoryEngine],
    ["deepl", new DeepLEngine(getDeeplKey)],
  ]);
}
