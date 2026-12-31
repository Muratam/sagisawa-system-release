/**
 * mermaid のコードを図（SVG の画像の URL）にする。コードは信頼できない入力なので、守りを 2 つ重ねる。
 * - mermaid 13 の render は画面の DOM に触れず、文字列だけを返す（run・mount・bindFunctions は DOM に差し込むので使わない）
 * - できた SVG は <img> の blob: としてだけ出す。画像の中のスクリプト・リンク・外部の読み込みは、ブラウザが止める
 */
export type Figure = { url: string; width: number; height: number };

/** 描いた図。生成途中の文が確定して部品が作り直されても、コードに戻らずに出せるように、ページを閉じるまで残す */
const drawn = new Map<string, Figure>();
export const drawnFigure = (code: string): Figure | null => drawn.get(code) ?? null;

/** 色と字は near の所の変数を使う。描けなければ失敗する（構文の誤り、大きすぎる図など）。ライブラリはここで初めて読み込む */
export async function drawFigure(code: string, near: Element): Promise<Figure> {
  const { default: mermaid } = await import("mermaid");
  const css = getComputedStyle(near);
  const token = (name: string) => css.getPropertyValue(name).trim();
  const series = [1, 2, 3, 4, 5, 6].map((n) => token(`--c${n}`));
  const { svg, width, height } = await mermaid.render("figure", code, {
    config: {
      // 外部の URL を SVG に書かせない
      securityLevel: "stricter",
      // 図のコードの中の設定（init の指定や前書き）では、画面に合わせた色と文字を変えさせない
      secure: ["theme", "themeVariables", "themeCSS", "darkMode", "fontFamily", "altFontFamily"],
      theme: "dark",
      themeVariables: {
        background: token("--surface"),
        primaryColor: token("--surface-3"),
        primaryTextColor: token("--ink"),
        primaryBorderColor: token("--ink-faint"),
        mainBkg: token("--surface-3"),
        nodeBorder: token("--ink-faint"),
        clusterBkg: token("--surface-2"),
        borderColorArray: series,
        seriesColorArray: series,
        plotColorArray: series,
        lineColor: token("--ink-soft"),
        fontFamily: token("--font-sans"),
      },
    },
  });
  const figure = { url: URL.createObjectURL(new Blob([svg], { type: "image/svg+xml" })), width, height };
  drawn.set(code, figure);
  return figure;
}
