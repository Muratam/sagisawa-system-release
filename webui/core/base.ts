const here = import.meta.url; // new URL に直に書くと、Vite が画像などの参照とみなして書き換える。

/** 配置先のベースパスの URL（末尾は /）。成果物では、この JS が入る assets/ の 1 つ上。開発サーバーでは / に置く。 */
export const BASE = import.meta.env?.DEV ? new URL("/", location.href) : new URL("../", here);
