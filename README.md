# 随译 SnapLex

截图翻译 + 划词查词的英语学习工具。**v0.1 已实现浏览器插件端**：选中单词即显音标与中文释义（内置离线词库，断网可用），选中句子一键翻译，生词本支持 Anki 导出。

> 配套文档：《随译SnapLex实现方案与上线指南.docx》（整体路线）、《截图翻译与划词查词工具产品设计文档.docx》（功能设计）

## 当前状态（v0.1.0）

| 功能 | 状态 |
|---|---|
| 划词查词（音标/释义/考试标签/词形） | ✅ 离线可用 |
| 变形还原（went→go、apples→apple） | ✅ 26,773 条映射 |
| 单词发音（美音/英音） | ✅ 系统语音 |
| 划词翻译句子（MyMemory 免 Key / DeepL） | ✅ 需联网 |
| 右键菜单"翻译选中文字" | ✅ |
| 生词本 + Anki/文本导出 | ✅ |
| 整页双语 / SM-2 复习 / 截图 OCR / 桌面端 | 🔜 后续版本 |

词库数据来自 [ECDICT](https://github.com/skywind3000/ECDICT)（MIT License，77 万词条精简为 25,406 条常用词，3.1MB）。

## 仓库结构

```
snaplex/
├─ packages/
│  ├─ core/          # 双端共享核心 (TS): 本地词典/词形还原/生词本/翻译引擎
│  ├─ dict-tools/    # 词库构建 (Python): ECDICT -> dict.json
│  └─ ui/            # 共享 UI 组件 (预留)
├─ apps/
│  ├─ extension/     # 浏览器插件 (Chrome/Edge, Manifest V3)
│  └─ desktop/       # Tauri 桌面端 (预留, 见实现方案文档)
```

## 快速开始（本地体验）

前置：Node ≥ 20、Python ≥ 3.10。

```bash
npm install                 # 安装依赖
npm run build:dict          # 生成词库 (首次需已下载 data/, 见下)
npm run build:ext           # 构建插件 -> apps/extension/dist/
```

词库原始数据（66MB，不入库）已由脚本自动放置在 `packages/dict-tools/data/`；换机器时手动下载：

```bash
curl -L -o packages/dict-tools/data/ecdict.csv https://raw.githubusercontent.com/skywind3000/ECDICT/master/ecdict.csv
curl -L -o packages/dict-tools/data/lemma.en.txt https://raw.githubusercontent.com/skywind3000/ECDICT/master/lemma.en.txt
```

### 在浏览器里加载

1. Chrome 打开 `chrome://extensions`（Edge 打开 `edge://extensions`）
2. 右上角打开「开发者模式」
3. 「加载已解压的扩展程序」→ 选择 `apps/extension/dist/`
4. 打开任意英文网页，双击一个单词试试；选中一句英文松开鼠标试试

## 打包与上架

```bash
npm -w apps/extension run pack   # 构建并打包 -> snaplex-extension-v0.1.0.zip (约1.3MB)
```

**Chrome Web Store**（chrome.google.com/webstore/devconsole，一次性 $5）：
1. 上传 zip → 填商店信息（截图 1280×800、图标 128×128 已在 dist/icons）
2. 隐私声明选"不收集数据"；权限理由逐条写：`storage`（存生词本与设置）、`contextMenus`（右键翻译）、`<all_urls>`（任意页面划词）、`api.mymemory.translated.net 等 host`（翻译接口）
3. 先"不公开"提交审核，自测通过后转为"公开"

**Edge Add-ons**（partner.microsoft.com，免费）：同一份 zip 直接导入提交。

## 开发

```bash
npm run typecheck   # 全仓 TS 类型检查
npm run build:ext   # 重新构建插件 (改代码后)
```

改词库筛选规则：编辑 `packages/dict-tools/scripts/build_dict.py`（`FREQ_RANK_LIMIT` / `MAX_ENTRIES`），重跑 `npm run build:dict`。

## 路线图

- **v0.2**：SM-2 间隔复习（生词本数据结构已预留字段）、整页双语翻译、设置页完善
- **v0.3**：写作辅助（输入框中译英）、考研/GRE 词表分层
- **v1.0**：Tauri 桌面端（F1 截图→OCR→翻译、贴图可再查词）、双商店上架

## 许可与致谢

- 词库：[ECDICT](https://github.com/skywind3000/ECDICT) by skywind3000，MIT License
- 代码：待定（建议 MIT，见设计文档第九章决策项）
