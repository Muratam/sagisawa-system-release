// 拡張の本体（runtime/chrome/extension/）のうち、画面が使うものの型。判定は本体にだけ置き、画面では行わない。

declare module "*/extension/consent.js" {
  export type StreamAsk = { id: string; kind: "stream"; who?: string; site: string; place: number; answer: null | "once" | "no" };
  export function loadAsks(): Promise<(StreamAsk | { kind: "site" | "act" })[]>;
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
