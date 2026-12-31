// 拡張の本体（runtime/chrome/extension/）のうち、画面が使うものの型。判定は本体にだけ置き、画面では行わない。

declare module "*/extension/consent.js" {
  export type Level = "deny" | "read" | "operate";
  export type Page = { title: string; sites: string[] };
  type Asked = { id: string; owner: string; who?: string; site: string; page?: Page };
  export type SiteAsk = Asked & { kind: "site"; needs: "read" | "operate"; answer?: undefined };
  export type ActAsk = Asked & {
    kind: "act";
    answer: null | "once" | "no";
    important: { name: string; lookup?: "tabs" | "browsing" | "visits"; final?: boolean; title?: string; text?: string; omitted?: number; fields?: { name: string; value: string }[]; files?: { name: string; size: number }[] };
  };
  export type StreamAsk = Asked & { kind: "stream"; place: number; answer: null | "once" | "no" };
  export type Ask = SiteAsk | ActAsk | StreamAsk;
  export type Lookup = "tabs" | "history";
  export type Choice = "deny" | "ask" | "always";
  export function readLookups(): Promise<Record<Lookup, { choice: Choice; granted: boolean }>>;
  export function loadAsks(): Promise<Ask[]>;
  export function decide(id: string, answer: "once" | "no"): Promise<void>;
}

declare module "*/extension/permits.js" {
  import type { Choice, Level, Lookup } from "*/extension/consent.js";
  export function assign(site: string, level: Level | null): Promise<void>;
  export function permit(site: string, level: Level, id?: string): void;
  export function welcome(level: "ask" | "read" | "operate"): void;
  export function chooseLookup(name: Lookup, choice: Choice): Promise<void>;
  export function lacking(site: string, level: Level): Promise<boolean>;
}

declare module "*/extension/status.js" {
  export function readStatus(): Promise<{ mode: string; state: { state?: string; host?: string; detail?: string }; halted: boolean; now: string; label: string }>;
}

declare module "*/extension/host.js" {
  export const HOST: string;
}
