/** PC 操作の配信の名前・ダイアログ・設定の画面が、開いている間だけ読むもの（許可・タブ・ウインドウなど） */
import { useCallback, useEffect, useRef, useState } from "react";
import { asError, type SystemError } from "../core/api.ts";
import type { Pc } from "../core/pc.ts";

export type Loaded<T> = {
  data: T | null;
  /** 最後に読めなかった理由。data があれば、それは古い */
  error: SystemError | null;
  /** 読み直す。読めなければ null で、理由は error */
  reload: () => Promise<T | null>;
  /** 書き込み、応答（済んだ後の姿）に入れ替える。できなければ読み直す。できたか。続けて何度も書き込むときは、途中で失敗しても済んだ分が残るように、最後の応答を put に渡す */
  write: (pc: Pc, key: string, what: string, send: (instance: string, put: (data: T) => void) => Promise<T>) => Promise<boolean>;
};

/** key が変わるたびに読み直す。先に始めた要求の応答で、後のものを上書きしない */
export function useLoaded<T>(key: string, load: () => Promise<T>): Loaded<T> {
  const [state, setState] = useState<{ data: T | null; error: SystemError | null }>({ data: null, error: null });
  const begun = useRef(0);
  const shown = useRef(0);
  const latest = useRef(load);
  useEffect(() => {
    latest.current = load;
  });
  const begin = useCallback(() => {
    const turn = ++begun.current;
    return (more: { data?: T; error: SystemError | null }) => {
      if (turn < shown.current) return;
      shown.current = turn;
      setState((old) => ({ ...old, ...more }));
    };
  }, []);
  const reload = useCallback(() => {
    const put = begin();
    return latest.current().then(
      (data) => {
        put({ data, error: null });
        return data;
      },
      (e) => {
        put({ error: asError(e) });
        return null;
      },
    );
  }, [begin]);
  useEffect(() => void reload(), [key, reload]);
  const write: Loaded<T>["write"] = async (pc, name, what, send) => {
    const put = begin();
    const data = await pc.run(name, what, (at) => send(at, (now) => begin()({ data: now, error: null })));
    if (data) put({ data, error: null });
    else void reload();
    return !!data;
  };
  return { ...state, reload, write };
}
