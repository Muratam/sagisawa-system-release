import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import { common } from "./build/common.ts";

const at = (path: string) => fileURLToPath(new URL(path, import.meta.url));

/** 画面が、どの版の本体からできたか。本体の operations.js が、画面だけ古いことに気づくために読む。 */
const version = {
  name: "version",
  generateBundle(this: { emitFile: (file: { type: "asset"; fileName: string; source: string }) => void }) {
    const manifest = JSON.parse(readFileSync(at("../runtime/chrome/extension/manifest.json"), "utf8")) as { version: string };
    this.emitFile({ type: "asset", fileName: "version.json", source: JSON.stringify(manifest.version) });
  },
};

/** Chrome 拡張の画面。拡張の本体の中の dist/ に出し、本体の popup.js が dist/popup.js を読む。 */
export default defineConfig({
  ...common,
  root: at("chrome"),
  publicDir: false,
  plugins: [...common.plugins, version],
  build: { ...common.build, outDir: at("../runtime/chrome/extension/dist"), rolldownOptions: { input: { popup: at("chrome/popup.tsx") }, output: { entryFileNames: "[name].js" } } },
});
