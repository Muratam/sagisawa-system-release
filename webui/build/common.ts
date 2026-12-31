import react from "@vitejs/plugin-react";
import type { UserConfig } from "vite";
import { styles } from "./styles.ts";

/** 2 つのビルドに共通の設定。画像も含めて外のファイルとして出し、CSP の下で data: やインラインを使わない。 */
export const common = {
  base: "./",
  plugins: [react(), styles()],
  build: { target: ["chrome126", "safari18"], emptyOutDir: true, assetsInlineLimit: 0, modulePreload: { polyfill: false } },
} satisfies UserConfig;
