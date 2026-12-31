/** 生成途中の文を、届いた量に合わせた速さで出す計算（smooth.ts が使う） */

const letters = new Intl.Segmenter("ja", { granularity: "grapheme" });

/** at から to までのうち、文字（絵文字などは組で 1 つ）の切れ目まで進めた位置 */
export function advance(text: string, at: number, to: number): number {
  if (to >= text.length) return text.length;
  let end = at;
  for (const x of letters.segment(text.slice(at, to + 64))) {
    const next = at + x.index + x.segment.length;
    if (next > to) break;
    end = next;
  }
  return end;
}

/** span（ms）は、届いた文を出し切るまでの時間。次が届く前に出し切って止まらないように、届く間隔より長くする */
export class Pace {
  /** last の時刻に出しているはずの所 */
  private pos = 0;
  private speed = 0; // 1 ミリ秒に出す字数
  private last = 0;
  private length = 0;
  private readonly span: number;
  constructor(span: number) {
    this.span = span;
  }

  /** now に出しているはずの所まで進める */
  go(now: number): number {
    this.pos = Math.min(this.length, this.pos + this.speed * Math.max(0, now - this.last));
    return this.hold(now);
  }

  /** 進めずに時刻だけを送る（止めている間の分を、後でまとめて出さない） */
  hold(now: number): number {
    this.last = Math.max(this.last, now);
    return this.pos;
  }

  /** at までは、もう出した */
  reach(at: number) {
    this.pos = Math.max(this.pos, at);
  }

  /** 文の長さが length になった。at は、別の文に替わったときの出し始めの所 */
  feed(length: number, at?: number) {
    // 前に届いた分が残っていれば、その速さより遅くしない（先に届いた文が span より遅れない）
    const least = at === undefined && this.pos < this.length ? this.speed : 0;
    if (at !== undefined) this.pos = at;
    this.length = length;
    this.speed = Math.max(least, (length - this.pos) / this.span);
  }
}
