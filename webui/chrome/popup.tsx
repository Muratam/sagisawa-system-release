import { useState } from "react";
import { Tabs } from "../shared/components/Tabs.tsx";
import { mount } from "../shared/mount.tsx";
import { Asks } from "./Asks.tsx";
import { Casts } from "./Casts.tsx";
import { Connection } from "./Connection.tsx";
import { History } from "./History.tsx";
import { useAsks } from "./hooks.ts";
import { Lookups } from "./Lookups.tsx";
import { Passing } from "./Passing.tsx";
import { Sites } from "./Sites.tsx";
import { text } from "./text.ts";
import s from "./popup.module.css";

const TABS = [{ id: "passing", label: text("passing") }, { id: "sites", label: text("sites") }, { id: "history", label: text("history") }] as const;

function Popup() {
  const { asks, changes } = useAsks();
  const [tab, setTab] = useState<(typeof TABS)[number]["id"]>("passing");
  return (
    <>
      <Connection />
      <Asks asks={asks} changes={changes} />
      <Casts />
      <Tabs label={text("name")} tabs={TABS} selected={tab} onChange={setTab} className={s.tabs}>
        <div className={s.panel}>{tab === "passing" ? <Passing asked={changes} /> : tab === "sites" ? <><Sites /><Lookups /></> : <History />}</div>
      </Tabs>
    </>
  );
}

// 緊急停止は、この画面が動かなくても押せるように、本体の popup.html にある。
mount(document.getElementById("screen")!, <Popup />);
