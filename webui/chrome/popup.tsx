import { mount } from "../shared/mount.tsx";
import { Grants } from "./Grants.tsx";
import { useHeld, useNow } from "./hooks.ts";
import { Notes } from "./Notes.tsx";
import { Stream } from "./Streams.tsx";
import s from "./popup.module.css";

/** 案内と、Chrome がこの画面でしか認めない許可だけを置く。ほかの設定と確認は、Web UI の「PC操作」で行う。 */
function Popup() {
  const { now, changes } = useNow();
  const held = useHeld(changes);
  if (!now) return null;
  return (
    <main>
      <Notes status={now.status} />
      {now.streams.length ? <section className={s.section}>{now.streams.map((ask) => <Stream key={ask.id} ask={ask} held={held} />)}</section> : null}
      <Grants missing={now.missing} />
    </main>
  );
}

// 描けたかは、本体の popup.js が main の有無で確かめる。
mount(document.getElementById("screen")!, <Popup />);
