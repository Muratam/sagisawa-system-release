/** localhost の画面枠。ポータルと同じ部品を置き、開いているホストと会話を URL のクエリに記録する */
import { useEffect, useRef, type Ref } from "react";
import { queryOfTarget, targetFromQuery } from "../core/place.ts";
import "../elements/index.tsx";
import type { NavigateEvent, SagisawaSystemElement } from "../elements/public.ts";
import { mount } from "../shared/mount.tsx";
import s from "./standalone.module.css";

declare module "react" {
  // eslint-disable-next-line @typescript-eslint/no-namespace -- React の型の足し方
  namespace JSX {
    interface IntrinsicElements {
      "sagisawa-system": HTMLAttributes<SagisawaSystemElement> & { ref?: Ref<SagisawaSystemElement> };
    }
  }
}

function Frame() {
  const ref = useRef<SagisawaSystemElement>(null);
  useEffect(() => {
    const system = ref.current;
    if (!system) return;
    const open = () => system.openConversation(targetFromQuery(location.search));
    const moved = ({ detail: { target, replace } }: NavigateEvent) => {
      const url = location.pathname + queryOfTarget(target, location.search);
      if (url !== location.pathname + location.search) history[replace ? "replaceState" : "pushState"](null, "", url);
    };
    open();
    system.addEventListener("navigate", moved);
    window.addEventListener("popstate", open);
    return () => {
      system.removeEventListener("navigate", moved);
      window.removeEventListener("popstate", open);
    };
  }, []);
  return (
    <div className={s.frame}>
      <sagisawa-system ref={ref} />
    </div>
  );
}

mount(document.body, <Frame />);
