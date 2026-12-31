/** <sagisawa-system-stream>。接続は client.ts、音は audio.ts に任せ、ここは映像を映して属性を伝えるだけ */
import { createSpeaker, type Speaker } from "./audio.ts";
import { createConnection } from "./client.ts";
import type { SagisawaSystemStreamElement, StreamConnection, StreamStatus } from "./public.ts";

const sheet = new CSSStyleSheet();
sheet.replaceSync(`
  :host { display: block; width: 100%; height: 100%; overflow: hidden; }
  :host([hidden]) { display: none; }
  video { display: block; width: 100%; height: 100%; }
`);

const FITS = ["contain", "cover", "fill"] as const;
/** ブラウザが、音を鳴らしてよい操作とみなすもの */
const GESTURES = ["pointerdown", "pointerup", "touchend", "click", "keydown"];
const PROPERTIES = ["name", "host", "volume", "muted", "fit", "active", "gain", "sinkId"] as const;

/** 0〜1 に収める。数でなければ 1 */
const ratio = (value: unknown): number => {
  const n = typeof value === "string" && !value.trim() ? NaN : Number(value ?? NaN);
  return Number.isNaN(n) ? 1 : Math.min(1, Math.max(0, n));
};

type View = { key: string; connection: StreamConnection; speaker: Speaker; end: AbortController };

class Stream extends HTMLElement implements SagisawaSystemStreamElement {
  static observedAttributes = ["name", "host", "volume", "muted", "fit", "active"];
  #video = document.createElement("video");
  #view: View | null = null;
  #gain = 1;
  #sinkId = "";
  #due = false;
  /** 最後に知らせた値 */
  #told = "closed false";

  constructor() {
    super();
    // 音は audio.ts が鳴らす。音のない映像は、いつでも自動で再生できる
    this.#video.muted = this.#video.autoplay = this.#video.playsInline = true;
    const root = this.attachShadow({ mode: "open" });
    root.adoptedStyleSheets = [sheet];
    root.append(this.#video);
  }

  // 属性のあるものは、属性だけに値を持つ
  get name(): string {
    return this.getAttribute("name") ?? "";
  }
  set name(value: string) {
    this.setAttribute("name", value);
  }
  get host(): string {
    return this.getAttribute("host") ?? "";
  }
  set host(value: string) {
    this.setAttribute("host", value);
  }
  get volume(): number {
    return ratio(this.getAttribute("volume"));
  }
  set volume(value: number) {
    this.setAttribute("volume", String(ratio(value)));
  }
  get muted(): boolean {
    return this.hasAttribute("muted");
  }
  set muted(on: boolean) {
    this.toggleAttribute("muted", !!on);
  }
  get fit(): SagisawaSystemStreamElement["fit"] {
    return FITS.find((fit) => fit === this.getAttribute("fit")) ?? "contain";
  }
  set fit(value: SagisawaSystemStreamElement["fit"]) {
    this.setAttribute("fit", value);
  }
  get active(): boolean {
    return this.getAttribute("active") !== "false";
  }
  set active(on: boolean) {
    if (on) this.removeAttribute("active");
    else this.setAttribute("active", "false");
  }
  get gain(): number {
    return this.#gain;
  }
  set gain(value: number) {
    this.fade(value, 0);
  }
  fade(gain: number, ms: number): void {
    this.#gain = ratio(gain);
    this.#view?.speaker.fade(this.#gain, ms);
  }
  get sinkId(): string {
    return this.#sinkId;
  }
  set sinkId(id: string) {
    this.#sinkId = id;
    this.#view?.speaker.setSink(id);
  }
  get status(): StreamStatus {
    return this.#view?.connection.status ?? "closed";
  }
  get soundBlocked(): boolean {
    return this.status === "playing" && !this.muted && !!this.#view?.speaker.blocked;
  }

  connectedCallback() {
    // この JS を読み込む前に付けられた値を、受け取り直す
    const early = this as Record<string, unknown>;
    for (const name of PROPERTIES) {
      if (!Object.hasOwn(this, name)) continue;
      const value = early[name];
      delete early[name];
      early[name] = value;
    }
    this.#plan();
  }
  disconnectedCallback() {
    this.#plan();
  }
  /** moveBefore で移しても、つないだままにする */
  connectedMoveCallback() {}
  attributeChangedCallback() {
    this.#plan();
  }

  /** 続けて変えた分と、文書の中での移動は、まとめて反映する */
  #plan() {
    if (this.#due) return;
    this.#due = true;
    queueMicrotask(() => {
      this.#due = false;
      this.#apply();
    });
  }

  #apply() {
    const { name, host } = this;
    const key = this.isConnected && this.active && name ? `${host}/${name}` : "";
    if (key !== (this.#view?.key ?? "")) {
      this.#stop();
      if (key) this.#start(key);
    }
    this.#video.style.objectFit = this.fit;
    this.#view?.speaker.setLevel(this.muted ? 0 : this.volume);
    this.#play();
    this.#tell();
  }

  #start(key: string) {
    const connection = createConnection({ name: this.name, host: this.host });
    const speaker = createSpeaker(() => this.#tell());
    const end = new AbortController();
    speaker.fade(this.#gain, 0);
    speaker.setSink(this.#sinkId);
    for (const type of GESTURES) window.addEventListener(type, speaker.resume, { capture: true, passive: true, signal: end.signal });
    const show = () => {
      if (document.hidden) return;
      speaker.resume();
      this.#play();
    };
    document.addEventListener("visibilitychange", show, { signal: end.signal });
    connection.subscribe(() => {
      this.#play();
      this.#tell();
    });
    this.#view = { key, connection, speaker, end };
  }

  #stop() {
    const view = this.#view;
    if (!view) return;
    this.#view = null;
    view.end.abort();
    view.connection.close();
    view.speaker.close();
    this.#video.srcObject = null;
  }

  /** 今の映像と音を流す。つなぎ直している間は最後の絵を残し、配信がなければ後ろを見せる */
  #play() {
    const { status } = this;
    this.#video.style.visibility = status === "playing" || status === "reconnecting" ? "" : "hidden";
    if (status !== "playing") return;
    const { speaker, connection } = this.#view!;
    speaker.play(connection.mediaStream.getAudioTracks()[0]);
    // 空の MediaStream を渡すと、つながるまでページの load が終わらない
    if (this.#video.srcObject !== connection.mediaStream) this.#video.srcObject = connection.mediaStream;
    if (this.#video.paused) this.#video.play().catch(() => {}); // 途中で映像が替わると失敗するが、autoplay で始まる
  }

  #tell() {
    const now = `${this.status} ${this.soundBlocked}`;
    if (now === this.#told) return;
    this.#told = now;
    this.dispatchEvent(new Event("statuschange"));
  }
}

customElements.define("sagisawa-system-stream", Stream);
