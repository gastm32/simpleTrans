# trans

一键三态（`EN` / `双语` / `中`）全界面翻译工具：Windows 桌面端 + Chrome/Edge 浏览器插件双端联动同一个悬浮主控按钮，支持任意软件与网页的单词、句子、段落实时翻译。

## 核心特性

- **唯一悬浮主控胶囊**：`[ ⏻ | EN | 双语 | 中 | ↻ ⚙ ⤓ ]`
  - **绝不抢焦点**（Win32 `WS_EX_NOACTIVATE`），高 DPI 自适应放大，支持随时一键开关（`⏻` / `Alt+P`）、隐藏到任务栏右下角托盘（`⤓` / `Alt+H`）。
- **三层智能翻译架构（两端自动协同）**：
  1. **浏览器网页（DOM 原生双语）**：Chrome/Edge 插件通过本地 WebSocket 与桌面按钮实时联动，页面自然撑开、120fps 丝滑跟随滚动；
  2. **现代桌面软件（Windows UI Automation 实时控件树）**：直接读取 Electron / VS Code / Notion / Discord / Office / WinUI 等窗口的真实文本控件与实时坐标，零 OCR 错字、零闪烁，无论滚轮、触控板、拖滚动条或流式输出都持续同步；
  3. **游戏 / 图片 / 扫描 PDF（WinRT OCR 自动兜底）**：不支持 UIA 的自绘界面自动切换为坐标级 OCR 覆盖层。
- **清爽高对比排版**：
  - **纯中文 (`中`)**：100% 实心原背景色原位汉化，精准匹配字号/字色/字重并防压行；
  - **双语 (`双语`)**：网页走原位双语，桌面软件右侧吸附「`trans · 双语伴读`」侧栏，绝不遮挡原软件按钮；
  - 自动跳过中文混排句、代码文件名、纯图标按钮 `aria-label` 与窗口控制按钮，并支持外部截图工具完整截取带译文画面。
- **零配置免 Key + 多大模型 API 管理**：
  - **新用户开箱即用**：API Key 为空时自动使用 **微软 Edge 批量通道 + Google 并发 + 本地 SQLite 缓存**；
  - **多 API 管理**：支持自由添加/切换/测试 Kimi (Moonshot)、DeepSeek、OpenAI、Gemini、硅基流动、本地 Ollama 等任意 OpenAI 兼容接口。
- **截图查词 & 生词本**：按 `F2` 框选任意单词离线秒查音标与释义（内置 25,000+ ECDICT 常用词库），选中句子/段落直连翻译，支持 Anki 导出。

## 快捷键一览

| 快捷键 | 功能 |
|---|---|
| `Alt + P` | 总开关：随时关闭 / 开启翻译 |
| `Alt + T` | 循环切换 `EN` → `双语` → `中` |
| `Alt + R` | 强制刷新重译当前窗口 |
| `Alt + H` | 隐藏 / 显示悬浮控制条 |
| `按住 Alt` | 临时透视底层原始英文，松开恢复 |
| `F2` | 截图框选查词 / 翻译句子 |

## 目录结构

```text
trans/
├─ apps/
│  ├─ desktop/        # Windows 桌面端 (Python + Win32 UIA/Layered Overlay + Kimi/Free 引擎 + 桥接服务)
│  └─ extension/      # Chrome / Edge 浏览器插件 (Manifest V3 + 整页三态 DOM + 离线词库)
├─ packages/
│  ├─ core/           # 双端共享 TS 核心 (词典/词形还原/生词本/翻译引擎)
│  └─ dict-tools/     # ECDICT 离线词库构建脚本
└─ 启动trans.bat      # Windows 一键启动脚本
```

## 快速开始

### 1. 桌面端（Windows 10/11，Python ≥ 3.10）

```bash
pip install -r apps/desktop/requirements.txt
```

安装完成后，直接双击根目录的 `启动trans.bat`，或在终端运行：

```bash
python apps/desktop/main.py
```

首次启动无需配置 API Key 即可直接使用免费免 Key 引擎；点击悬浮条上的 `⚙` 可添加 Kimi / DeepSeek / OpenAI / Gemini / Ollama 等大模型 API，配置文件安全保存在 `%APPDATA%\trans\config.json`。

### 2. 浏览器插件端（Chrome / Edge，Node ≥ 20）

```bash
npm install
npm run build:ext
```

1. 打开 `chrome://extensions`（或 `edge://extensions`）并开启「开发者模式」；
2. 点击「加载已解压的扩展程序」，选择 `apps/extension/dist/`；
3. 打开插件弹窗看到 **`桌面已联动 ✓`** 即完成双端互通。

## 许可与致谢

- 离线词库数据源自 [ECDICT](https://github.com/skywind3000/ECDICT)（MIT License）。
- 本项目采用 MIT License 开源。
