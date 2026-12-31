/** elements.js で公開する Web Components */
import { hub } from "../core/hub.ts";
import { mount } from "../shared/mount.tsx";
import { SystemScreen } from "../system/System.tsx";
import type { AlertChangeEvent, ConversationTarget, NavigateEvent, SagisawaSystemElement } from "./public.ts";
import "./elements.css";

export type * from "./public.ts";

class System extends HTMLElement implements SagisawaSystemElement {
  #active = true;
  #states = this.attachInternals().states;
  #undo: (() => void)[] = [];

  get active(): boolean {
    return this.#active;
  }
  set active(on: boolean) {
    this.#active = !!on;
    this.#states[on ? "delete" : "add"]("inactive");
    if (this.isConnected) hub.setMode(on ? "shown" : "hidden");
  }

  connectedCallback() {
    // この JS を読み込む前に付けられた値を、受け取り直す
    if (Object.hasOwn(this, "active")) {
      const { active } = this;
      delete (this as Partial<System>).active;
      this.active = active;
    }
    let alert: AlertChangeEvent["detail"]["alert"] = null;
    const tellAlert = () => {
      if (hub.mark() === alert) return;
      alert = hub.mark();
      this.dispatchEvent(new CustomEvent("alertchange", { detail: { alert } }) satisfies AlertChangeEvent);
    };
    this.#undo = [
      hub.onNavigate((detail) => this.dispatchEvent(new CustomEvent("navigate", { detail }) satisfies NavigateEvent)),
      hub.subscribe(tellAlert),
      mount(this.shadowRoot ?? this.attachShadow({ mode: "open" }), <SystemScreen />),
    ];
    hub.setMode(this.#active ? "shown" : "hidden");
    // 置き直したときは、前からの印を知らせる
    tellAlert();
  }
  disconnectedCallback() {
    for (const stop of this.#undo) stop();
    hub.setMode(null);
  }

  openConversation(target: ConversationTarget): void {
    hub.open(target);
  }
  refresh(): void {
    hub.refresh();
  }
}

customElements.define("sagisawa-system", System);
