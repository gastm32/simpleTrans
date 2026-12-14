/**
 * trans 核心类型定义
 * 双端共享: 浏览器插件 / 桌面端
 */

/** 精简词库中的词条 (数组形式以节省体积) */
export type RawEntry = [
  phonetic: string,
  translation: string,
  tag: string,
  exchange: string,
];

/** 词库文件结构 (由 packages/dict-tools/scripts/build_dict.py 生成) */
export interface DictData {
  v: number;
  count: number;
  entries: Record<string, RawEntry>;
  /** 反向词形映射: inflected -> base (went -> go) */
  lemma: Record<string, string>;
}

/** 查词结果 */
export interface DictEntry {
  word: string;
  phonetic: string;
  translation: string;
  /** 考试标签: zk gk cet4 cet6 ky toefl ielts gre */
  tag: string;
  /** 词形变化原始串, 如 "d:went/p:gone/i:going/3:goes" */
  exchange: string;
}

export interface LookupResult {
  /** 查询的原始词 (可能是变形, 如 went) */
  original: string;
  /** 命中词条 (可能是原形, 如 go) */
  entry: DictEntry;
  /** 是否经过词形还原 */
  lemmatized: boolean;
}

/** 生词本记录 */
export interface WordRecord {
  word: string;
  phonetic: string;
  translation: string;
  addedAt: number;
  /** SM-2 间隔复习字段 (v0.1 仅存储, 复习界面后续版本提供) */
  review: {
    reps: number;
    interval: number; // 天
    ease: number; // SM-2 难度因子
    due: number; // 时间戳
  };
}

/** 翻译引擎接口 */
export interface TranslateEngine {
  readonly id: string;
  readonly name: string;
  /** 是否开箱即用 (无需 API Key) */
  readonly free: boolean;
  translate(text: string, from: string, to: string): Promise<string>;
}

/** 全界面三态模式: en=英语原样 | bi=双语对照 | zh=纯中文 */
export type PageMode = "en" | "bi" | "zh";

/** 插件消息协议 (content <-> background <-> desktop bridge) */
export const MSG = {
  TRANSLATE: "snaplex:translate",
  TRANSLATE_BATCH: "snaplex:translate:batch",
  PAGE_MODE_SET: "snaplex:pageMode:set",
  PAGE_MODE_GET: "snaplex:pageMode:get",
  BRIDGE_STATUS: "snaplex:bridge:status",
  WORD_GET: "snaplex:wordbook:get",
  WORD_ADD: "snaplex:wordbook:add",
  WORD_REMOVE: "snaplex:wordbook:remove",
  SETTINGS_GET: "snaplex:settings:get",
  SETTINGS_SET: "snaplex:settings:set",
  SHOW_CARD: "snaplex:card:show",
} as const;

export interface ExtensionSettings {
  /** 划词查词启用 */
  enabled: boolean;
  /** 选中整句时是否自动弹翻译 */
  autoTranslatePhrase: boolean;
  /** 发音口音 */
  accent: "us" | "uk";
  /** 翻译引擎 id: kimi | google | mymemory | deepl */
  engine: string;
  /** DeepL API Key (可选) */
  deeplKey: string;
  /** Kimi API Key (可选；若桌面端已运行则自动优先复用桌面端 Kimi 与缓存) */
  kimiKey?: string;
  /** Kimi API 端点 (留空自动探测 .cn / .ai) */
  kimiBaseUrl?: string;
  /** Kimi 模型 (留空自动选最快可用模型) */
  kimiModel?: string;
  /** 当前三态模式 */
  pageMode?: PageMode;
}
