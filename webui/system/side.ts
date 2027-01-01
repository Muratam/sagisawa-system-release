/** 鷺沢システムのタブの右の欄: つまみの切り替え・行の短い文・なぞった行の詳細の置き場所 */

/** 右の欄のつまみ: ask はチャット（一番下にパートナー）、work は作業中の欄、pc は PC 操作。履歴はチャットの側だけにあり、出しているチャットのつまみをもう一度押すと切り替わる */
export type SideKnob = "ask" | "work" | "pc";

/** 右の欄の中身: ask はチャット、past は履歴、work は作業中の欄、pc は PC 操作 */
export type SidePane = "ask" | "past" | "work" | "pc";

/** 中身 → そのつまみ */
export const knobOfPane = (pane: SidePane): SideKnob => (pane === "past" ? "ask" : pane);

/**
 * つまみを押した後の欄。
 * pane は今の中身、over は狭い幅（重ねる欄）か、open は重ねる欄が開いているか（広い幅はいつも真）、on はそのつまみが選択中か（狭い幅）。
 * - 出している中身のつまみ（広い幅、狭い幅で開いている間）: チャットは履歴と切り替える（会話を移すのは、チャットに戻すときだけ）。ほかは、広い幅では何も変えず、重ねる欄なら閉じる
 * - 広い幅・開いている重ねる欄でほかのつまみ: そのつまみの中身にし、会話を移す（move）
 * - 閉じている重ねる欄: 選択中でないつまみは会話を移すだけ（try。移せなければ欄を開く）。選択中のつまみは欄を開く（履歴を出していたなら履歴のまま）
 * - PC 操作は、左に設定を開いていても、会話はそのままにし、1 回で欄を開く
 * 戻り値の move は会話を移すか（"try" は移せなければ開く）、open は重ねる欄を開いたままにするか
 */
export function knobPress(pane: SidePane, knob: SideKnob, s: { over: boolean; open: boolean; on: boolean }): { pane: SidePane; open: boolean; move: "yes" | "try" | "no" } {
  const mine = knobOfPane(pane) === knob;
  if (s.open && mine) {
    if (knob !== "ask") return { pane, open: !s.over, move: "no" };
    return pane === "ask" ? { pane: "past", open: true, move: "no" } : { pane: "ask", open: true, move: "yes" };
  }
  if (knob === "pc") return { pane: knob, open: true, move: "no" };
  if (s.open) return { pane: knob, open: true, move: "yes" };
  // 閉じている重ねる欄
  if (!s.on) return { pane: knob, open: false, move: "try" };
  return { pane: mine ? pane : knob, open: true, move: "no" };
}

/** 手順の名前を行の様子に使う形に（頭の番号「7/12」と括弧の中を省く。何も残らなければ元のまま） */
export function stepWord(name: string): string {
  const cut = name.replace(/^\s*\d+\/\d+\s+/, "").replace(/（[^）]*）|\([^)]*\)/g, "").replace(/\s+/g, " ").trim();
  return cut || name.trim();
}

/** 待っている時間「12分」「1時間5分」（1 分より短い・分からなければ ""） */
export function waitWord(sinceMs: number | null, now: number): string {
  if (sinceMs === null || !now) return "";
  const m = Math.floor((now - sinceMs) / 60000);
  if (m < 1) return "";
  return m < 60 ? `${m}分` : `${Math.floor(m / 60)}時間${m % 60 ? `${m % 60}分` : ""}`;
}

type Rect = { top: number; left: number; right: number; bottom: number };

/**
 * なぞった行の詳細の置き場所（画面の座標・px）: 行の下（入らなければ上、どちらも入らなければ広い側で高さを詰める）。
 * 右の端を行の右の端にそろえ（右の欄は画面の右にあるので、左の会話の側へ伸ばす）、画面の左右の端から margin より内に入れる。
 * size は詳細の大きさ、view は画面の大きさ。maxH は詳細の高さの上限（入りきらないときだけ size.h より小さい）
 */
export function tipPlace(row: Rect, size: { w: number; h: number }, view: { w: number; h: number }, gap = 6, margin = 8): { top: number; left: number; maxH: number } {
  const w = Math.min(size.w, view.w - margin * 2);
  const left = Math.max(margin, Math.min(row.right - w, view.w - margin - w));
  const below = view.h - margin - (row.bottom + gap);
  const above = row.top - gap - margin;
  if (size.h <= below) return { top: row.bottom + gap, left, maxH: size.h };
  if (size.h <= above) return { top: row.top - gap - size.h, left, maxH: size.h };
  if (below >= above) return { top: row.bottom + gap, left, maxH: Math.max(0, below) };
  const h = Math.max(0, above);
  return { top: row.top - gap - h, left, maxH: h };
}
