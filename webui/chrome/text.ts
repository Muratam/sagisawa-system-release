import type { ReactNode } from "react";
import messages from "../../runtime/chrome/extension/_locales/ja/messages.json";

// chrome.i18n は、拡張を読み込んだときの文言を返す。画面だけ新しくなったときに空の文を出さないように、画面の文言はビルドで取り込む。
type Name = keyof typeof messages;
type Message = { message: string; placeholders?: Record<string, { content: string }> };

/** 文言。$名前$ の所に values を順に入れる。values の中の $ は、そのまま出す。 */
export const text = (name: Name, ...values: string[]) => parts(name, values).join("");

/** 文言に、文字のほかに要素も入れる。 */
export function parts<T extends ReactNode>(name: Name, values: readonly T[]): (string | T)[] {
  const { message, placeholders = {} }: Message = messages[name];
  return message.split(/\$(\w+)\$/).map((each, at) => (at % 2 ? values[Number(placeholders[each].content.slice(1)) - 1] : each));
}

/** 拡張が決める名前の文言。まだない名前なら空。 */
export const lookup = (name: string) => (Object.hasOwn(messages, name) ? text(name as Name) : "");

export const clock = (time: number | string) => new Date(time).toLocaleTimeString("ja-JP", { hour: "2-digit", minute: "2-digit" });
