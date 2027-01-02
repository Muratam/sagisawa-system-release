// 拡張の本体（runtime/chrome/extension/）のうち、画面が使うものの型。判定は本体にだけ置き、画面では行わない。

declare module "*/extension/consent.js" {
  export type StreamAsk = { id: string; kind: "stream"; who?: string; site: string; place: number; answer: null | "no" };
  export function siteOf(address: string): string;
  export function siteNamed(text: string): string;
  export function loadAsks(): Promise<(StreamAsk | { kind: "site" | "act" })[]>;
}

declare module "*/extension/instruction.js" {
  /** owner は「ホスト名/会話の番号/識別子」。接続先のホストの会話なら、ホスト名は空（runtime/chrome/__init__.py の Owner） */
  export type Instruction = { markdown: string; owner: string; who: string };
  export function readInstruction(tab: number): Promise<Instruction | null>;
  export function clearInstruction(tab: number): Promise<void>;
}

declare module "*/extension/permits.js" {
  export type Missing = { kind: "default" | "history" } | { kind: "site"; site: string };
  type Permits = object;
  export function readPermits(): Promise<Permits>;
  export function missingOf(permits: Permits): Missing[];
  export function grant(missing: readonly Missing[]): Promise<boolean>;
}

declare module "*/extension/status.js" {
  export type Status = { now: string; label: string; detail: string; host: string; outdated: boolean; waiting: number };
  export function readStatus(): Promise<Status>;
}

declare module "*/extension/offscreen.js";
