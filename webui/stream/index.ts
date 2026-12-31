/** stream.js で公開する、配信の視聴。HTML を使わないなら openStream だけで足りる */
import "./element.ts";

export type * from "./public.ts";
export { openStream } from "./client.ts";
