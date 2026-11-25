/**
 * 随译 SnapLex 插件构建脚本
 * esbuild 打包 TS -> dist/ + 拷贝静态资源, 产出可直接「加载已解压的扩展程序」的目录
 */
import { build } from "esbuild";
import { cp, rm, mkdir } from "node:fs/promises";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import path from "node:path";

const ROOT = path.dirname(fileURLToPath(import.meta.url)); // apps/extension
const CORE = path.resolve(ROOT, "../../packages/core/src/index.ts");
const DIST = path.join(ROOT, "dist");

async function main() {
  await rm(DIST, { recursive: true, force: true });
  await mkdir(DIST, { recursive: true });

  await build({
    entryPoints: {
      content: path.join(ROOT, "src/content.ts"),
      background: path.join(ROOT, "src/background.ts"),
      popup: path.join(ROOT, "src/popup.ts"),
    },
    outdir: DIST,
    bundle: true,
    format: "iife",
    target: ["chrome110"],
    minify: true,
    sourcemap: false,
    alias: { "@snaplex/core": CORE },
    logLevel: "info",
  });

  // 静态资源
  const copies = [
    [path.join(ROOT, "manifest.json"), path.join(DIST, "manifest.json")],
    [path.join(ROOT, "popup.html"), path.join(DIST, "popup.html")],
    [path.join(ROOT, "public/dict.json"), path.join(DIST, "dict.json")],
    [path.join(ROOT, "public/icons"), path.join(DIST, "icons")],
  ];
  for (const [src, dest] of copies) {
    if (!existsSync(src)) {
      throw new Error(`缺少构建输入: ${src} (先运行 npm run build:dict / make_icons.py)`);
    }
    await cp(src, dest, { recursive: true });
  }

  console.log("\n✅ 构建完成: apps/extension/dist/");
  console.log("   开发调试: chrome://extensions -> 开发者模式 -> 加载已解压的扩展程序 -> 选 dist 目录");
  console.log("   打包上架: npm -w apps/extension run pack -> snaplex-extension-v{版本}.zip");
}

main().catch((e) => {
  console.error("构建失败:", e);
  process.exit(1);
});
