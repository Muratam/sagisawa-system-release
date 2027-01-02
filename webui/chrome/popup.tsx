import { mount } from "../shared/mount.tsx";
import { Asks } from "./Asks.tsx";
import { Grants } from "./Grants.tsx";
import { Instruction } from "./Instruction.tsx";
import { useNow } from "./hooks.ts";
import { Notes } from "./Notes.tsx";
import { Owner } from "./Owner.tsx";
import { Stream } from "./Streams.tsx";
import { text } from "./text.ts";
import s from "./popup.module.css";

/** 確認待ちと、案内と、配信に読取の許可が要ることと、配信を待っているタブと、Chrome がこの画面でしか認めない許可を置く。中身の増減で確認のボタンが動かないように、確認待ちを一番上にする。今のタブのサイトの許可は、本体の popup.html と popup.js にあり、その隣に担当（Owner）を差し込む。ほかの設定は、Web UI の「PC操作」で行う。 */
function Popup() {
  const now = useNow();
  if (!now) return null;
  return (
    <main>
      <Asks waiting={now.status.waiting} seen={now.seen} />
      <Owner />
      {now.unread ? <p className={`${s.section} ${s.warn}`}>{text("stream_unread")}</p> : null}
      <Notes status={now.status} />
      {now.streams.length ? <section className={s.section}>{now.streams.map((ask) => <Stream key={ask.id} ask={ask} />)}</section> : null}
      <Grants missing={now.missing} />
      {now.instruction ? <Instruction {...now.instruction} /> : null}
    </main>
  );
}

// 描けたかは、本体の popup.js が main の有無で確かめる。
mount(document.getElementById("screen")!, <Popup />);
