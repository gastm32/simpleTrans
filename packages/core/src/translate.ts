/**
 * 翻译引擎抽象层
 * - MyMemory: 免 Key 开箱即用 (每日限额, 适合生词/短句)
 * - DeepL: 官方 Free 档, 质量最佳, 需注册 Key (settings 中填写)
 * 统一由插件 background / 桌面主进程调用 (扩展页 fetch 受 host_permissions 保护)
 */
import type { TranslateEngine } from "./types";

export class GoogleFreeEngine implements TranslateEngine {
  readonly id = "google";
  readonly name = "Google 翻译 (免Key)";
  readonly free = true;

  async translate(text: string, from: string, to: string): Promise<string> {
    const target = to === "zh" ? "zh-CN" : to;
    const url = `https://translate.googleapis.com/translate_a/single?client=gtx&sl=${from}&tl=${target}&dt=t&q=${encodeURIComponent(text)}`;
    const r = await fetch(url);
    if (!r.ok) throw new Error(`Google 翻译 HTTP ${r.status}`);
    const data = (await r.json()) as unknown;
    if (!Array.isArray(data) || !Array.isArray(data[0])) {
      throw new Error("Google 翻译解析失败");
    }
    const translated = data[0].map((item: any) => item?.[0] ?? "").join("");
    return decodeEntities(translated);
  }
}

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

export interface KimiConfigGetter {
  getKey: () => string | undefined;
  getBaseUrl?: () => string | undefined;
  getModel?: () => string | undefined;
}

const KIMI_CANDIDATE_URLS = ["https://api.moonshot.cn/v1", "https://api.moonshot.ai/v1"];
const KIMI_PREFERRED_MODELS = [
  "kimi-k3.1-pro-highspeed",
  "kimi-k3",
  "kimi-k3.1-pro",
  "kimi-k2-turbo-preview",
  "kimi-k2.5",
  "kimi-k2.6",
  "moonshot-v1-8k",
];

const KIMI_BATCH_SYSTEM_PROMPT =
  "你是专业软件界面本地化与英文文档翻译专家。请将输入 JSON 数组中的每一项英文精准、自然地翻译为简体中文。\n" +
  "1. 界面按钮、菜单、标签译文必须简短地道。\n" +
  "2. 句子和段落流畅自然，保留代码标识符与常见品牌专有名词。\n" +
  '3. 严格输出 JSON：{"translations":[{"id":0,"zh":"..."}]}，不要输出 Markdown 代码块标记或多余解释。';

export class KimiEngine implements TranslateEngine {
  readonly id = "kimi";
  readonly name = "Kimi 大模型 (推荐)";
  readonly free = false;

  private resolvedBaseUrl = "";
  private resolvedModel = "";

  constructor(private cfg: KimiConfigGetter) {}

  private async ensureEndpoint(): Promise<{ baseUrl: string; model: string; key: string }> {
    const key = (this.cfg.getKey() ?? "").trim();
    if (!key) throw new Error("未配置 Kimi API Key");

    const customBase = (this.cfg.getBaseUrl?.() ?? "").trim().replace(/\/+$/, "");
    const customModel = (this.cfg.getModel?.() ?? "").trim();
    if (customBase && customModel) {
      return { baseUrl: customBase, model: customModel, key };
    }
    if (!customBase && !customModel && this.resolvedBaseUrl && this.resolvedModel) {
      return { baseUrl: this.resolvedBaseUrl, model: this.resolvedModel, key };
    }

    const candidates = customBase ? [customBase] : KIMI_CANDIDATE_URLS;
    let lastErr = "";
    for (const base of candidates) {
      try {
        const r = await fetch(`${base}/models`, {
          headers: { Authorization: `Bearer ${key}` },
        });
        if (r.ok) {
          const data = (await r.json()) as { data?: { id?: string }[] };
          const ids = (data.data ?? []).map((x) => x.id).filter((x): x is string => Boolean(x));
          const model = customModel || pickBestKimiModel(ids);
          this.resolvedBaseUrl = base;
          this.resolvedModel = model;
          return { baseUrl: base, model, key };
        }
        lastErr = `${base} HTTP ${r.status}`;
      } catch (e) {
        lastErr = String(e);
      }
    }
    if (customBase) {
      return { baseUrl: customBase, model: customModel || "kimi-k3.1-pro-highspeed", key };
    }
    throw new Error(`无法连接 Kimi API (${lastErr})`);
  }

  async translateBatch(texts: string[], contextHint = "网页内容"): Promise<Record<string, string>> {
    if (!texts.length) return {};
    const { baseUrl, model, key } = await this.ensureEndpoint();
    const items = texts.map((text, id) => ({ id, text }));
    const body: Record<string, unknown> = {
      model,
      messages: [
        { role: "system", content: KIMI_BATCH_SYSTEM_PROMPT },
        { role: "user", content: `场景：${contextHint}\n待翻译列表：\n${JSON.stringify(items)}` },
      ],
      temperature: 0.2,
      response_format: { type: "json_object" },
    };
    if (model.toLowerCase().includes("k3")) {
      body.reasoning_effort = "low";
    }

    let r = await fetch(`${baseUrl}/chat/completions`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${key}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify(body),
    });

    if (r.status === 400) {
      const errTxt = (await r.text()).toLowerCase();
      let changed = false;
      for (const field of ["reasoning_effort", "temperature", "response_format"]) {
        if (errTxt.includes(field) && field in body) {
          delete body[field];
          changed = true;
        }
      }
      if (changed) {
        r = await fetch(`${baseUrl}/chat/completions`, {
          method: "POST",
          headers: {
            Authorization: `Bearer ${key}`,
            "Content-Type": "application/json",
          },
          body: JSON.stringify(body),
        });
      }
    }

    if (!r.ok) {
      throw new Error(`Kimi HTTP ${r.status}`);
    }
    const data = (await r.json()) as {
      choices?: { message?: { content?: string } }[];
    };
    const raw = (data.choices?.[0]?.message?.content ?? "").trim();
    const cleaned = raw.replace(/^```(?:json)?\s*/i, "").replace(/\s*```$/i, "");
    const match = cleaned.match(/(\{[\s\S]*\}|\[[\s\S]*\])/);
    const parsed = JSON.parse(match ? match[1] : cleaned) as
      | { translations?: { id: number; zh?: string; translation?: string }[] }
      | { id: number; zh?: string; translation?: string }[];

    const arr = Array.isArray(parsed) ? parsed : parsed?.translations ?? [];
    const out: Record<string, string> = {};
    for (const row of arr) {
      if (row && typeof row.id === "number" && row.id >= 0 && row.id < texts.length) {
        const zh = (row.zh ?? row.translation ?? "").trim();
        if (zh) out[texts[row.id]] = zh;
      }
    }
    return out;
  }

  async translate(text: string, _from: string, _to: string): Promise<string> {
    const res = await this.translateBatch([text], "划词句子/段落");
    return res[text] ?? text;
  }
}

function pickBestKimiModel(ids: string[]): string {
  const map = new Map(ids.map((id) => [id.toLowerCase(), id]));
  for (const p of KIMI_PREFERRED_MODELS) {
    const hit = map.get(p.toLowerCase());
    if (hit) return hit;
  }
  const chat = ids.filter((id) => !/embed|audio|whisper|tts|ocr/i.test(id));
  return chat[0] ?? ids[0] ?? "kimi-k3.1-pro-highspeed";
}

export const googleFreeEngine = new GoogleFreeEngine();
export const myMemoryEngine = new MyMemoryEngine();

/** 引擎注册表 (background 持有; 设置中保存 engine id + key) */
export function createEngines(
  getDeeplKey: () => string | undefined,
  kimiCfg?: KimiConfigGetter
): Map<string, TranslateEngine> {
  const m = new Map<string, TranslateEngine>([
    ["google", googleFreeEngine],
    ["mymemory", myMemoryEngine],
    ["deepl", new DeepLEngine(getDeeplKey)],
  ]);
  if (kimiCfg) {
    m.set("kimi", new KimiEngine(kimiCfg));
  }
  return m;
}
