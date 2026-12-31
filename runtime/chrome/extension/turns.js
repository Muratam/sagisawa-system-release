// 断る理由と、操作の順番。
import "./address.js";

// message は texts.py の ERRORS のキー。more は、そのまま応答に加える項目。
export class Refused extends Error {
  constructor(reason, more = {}) {
    super(reason);
    this.more = more;
  }
}

// 失敗を、応答に入れる形にする。
export const reasonOf = (error) =>
  error instanceof Refused ? { reason: error.message, more: error.more } : { reason: "failed", more: { detail: maskText(String(error?.message ?? error)) } };

const turns = new Map();

// 同じ key の仕事を、受け付けた順に 1 つずつ行う。key を配列で渡すと、そのすべての順番を待つ。一度に全部へ並ぶので、互いに待ち合うことはない。
export function inTurn(key, work) {
  const keys = [key].flat();
  const turn = Promise.all(keys.map((each) => turns.get(each))).then(work);
  const done = turn.catch(() => {}).then(() => keys.forEach((each) => turns.get(each) === done && turns.delete(each)));
  for (const each of keys) turns.set(each, done);
  return turn;
}

// 時間内に終わらなければ、理由を付けて断る。待っていた仕事は止められないので、page.run が due を見て始めないようにしている。
export function within(work, due, reason) {
  let timer;
  const late = new Promise((_, reject) => (timer = setTimeout(() => reject(new Refused(reason)), Math.max(0, due - Date.now()))));
  return Promise.race([work, late]).finally(() => clearTimeout(timer));
}

// ドラッグで、押した後と離す前に待つ時間と、動かす間隔
export const HOLD = 100;
export const STEP = 25;

// ランタイムと同じ形の時刻
export const isoOf = (time) => new Date(time).toISOString().replace("Z", "+00:00");

export const sleep = (time) => new Promise((resolve) => setTimeout(resolve, time));
