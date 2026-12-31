import { useEffect, useState } from "react";
import { HOST } from "../../runtime/chrome/extension/host.js";
import { Button } from "../shared/components/Button.tsx";
import { Select } from "../shared/components/Select.tsx";
import { useHeld } from "./hooks.ts";
import { text } from "./text.ts";
import s from "./popup.module.css";

type Receiver = { owner: string; who: string; title: string };
type Group = Receiver & { ids: number[] };
type Picked = { id: number; title: string };
type View = { picked: readonly Picked[]; groups: readonly Group[]; moves: number };

const USER = "user"; // 渡す先が会話ではなく本人
const idsOf = (tabs: readonly Picked[]) => tabs.map(({ id }) => id);

/** 渡すのは、Chrome で選んでいるタブ（⌘ や Shift で複数選べる）。 */
async function look(): Promise<Omit<View, "moves">> {
  const tabs = await chrome.tabs.query({ highlighted: true, currentWindow: true });
  const picked = tabs.filter(({ url, pendingUrl }) => /^https?:/.test(url || pendingUrl || "")).map(({ id, title }) => ({ id: id!, title: title ?? "" }));
  const { result: groups = [] } = await chrome.runtime.sendMessage({ handover: "groups" });
  return { picked, groups };
}

/** 終わった会話のグループも残っているので、ランタイムに確かめてから出す。止まっていれば確かめられないので、グループのある会話を出す。 */
async function confirm(groups: readonly Group[]): Promise<Receiver[]> {
  const known = groups.map(({ owner, who, title }) => ({ owner, who, title }));
  return (await chrome.runtime.sendNativeMessage(HOST, { receivers: known }).catch(() => ({ receivers: known }))).receivers;
}

/** 渡せる会話。list の後ろに足していくので、一覧を開いている間に届いても、選ぶ物がずれない。 */
const optionsOf = (receivers: readonly Receiver[] | null, holders: readonly (Group | undefined)[]) => {
  const only = holders.every((each) => each && each === holders[0]) ? holders[0]?.owner : undefined; // すべて同じ会話のタブなら、その会話には渡せない。
  return [
    { id: "", name: text(receivers ? "pass_choose" : "pass_asking") },
    ...(holders.some(Boolean) ? [{ id: USER, name: text("pass_user") }] : []),
    ...(receivers ?? []).filter(({ owner }) => owner !== only).map(({ owner, who }) => ({ id: owner, name: who || text("unknown_chat") })),
  ];
};

/** タブを渡す欄。実際に渡すのは本体の handover.js。asked は上の確認待ちや接続の欄が変わった回数で、その直後も押せなくする。 */
export function Passing({ asked }: { asked: number }) {
  const [{ picked, groups, moves }, setView] = useState<View>({ picked: [], groups: [], moves: 0 });
  const [receivers, setReceivers] = useState<readonly Receiver[] | null>(null);
  const [chosen, setChosen] = useState("");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState(text("pass_note"));
  const held = useHeld(asked + moves); // どちらも増えるだけなので、和も変わるたびに増える。

  const [read] = useState(() => async () => {
    const found = await look();
    setView((before) => ({ ...found, moves: before.moves + Number(idsOf(before.picked).join() !== idsOf(found.picked).join()) }));
    return found.groups;
  });
  useEffect(() => {
    const again = () => void read();
    chrome.tabs.onHighlighted.addListener(again);
    read().then(confirm).then(setReceivers);
    return () => chrome.tabs.onHighlighted.removeListener(again);
  }, [read]);

  const holders = picked.map(({ id }) => groups.find(({ ids }) => ids.includes(id)));
  const options = optionsOf(receivers, holders);
  const target = options.find(({ id }) => id === chosen) ?? options[0];

  async function pass() {
    const to = target.id === USER ? null : receivers!.find(({ owner }) => owner === target.id);
    setBusy(true);
    setNote(text("pass_busy"));
    const { error } = await chrome.runtime.sendMessage({ handover: { ids: idsOf(picked), to } });
    setNote(error ? text("pass_failed") : text("pass_done", target.name));
    setBusy(false);
    setChosen("");
    read();
  }

  return (
    <>
      <ul className={s.picked}>
        {picked.map(({ id, title }, at) => <li key={id}>{holders[at] ? text("pass_held", title, holders[at].who) : title}</li>)}
        {picked.length ? null : <li>{text("pass_none")}</li>}
      </ul>
      <div className={s.line}>
        <Select bare label={text("pass_choose")} options={options} value={target.id} onChange={setChosen} className={s.receiver} />
        <Button disabled={busy || held || !picked.length || !target.id} onClick={pass}>{text("pass")}</Button>
      </div>
      <p className={s.note} role="status">{note}</p>
    </>
  );
}
