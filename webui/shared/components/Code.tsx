/** コードの囲みと、コピーのボタン */
import { useEffect, useRef, useState } from "react";
import s from "./Markdown.module.css";

/** コピー（枠の外なので navigator.clipboard が使える。http などで使えなければ選んでコピー）。できたか */
export async function copyText(t: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(t);
    return true;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = t;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.append(ta);
    ta.select();
    const done = document.execCommand("copy");
    ta.remove();
    return done;
  }
}

export function CopyButton({ text, className }: { text: string; className?: string }) {
  const [done, setDone] = useState(false);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  return (
    <button
      type="button"
      className={className}
      onClick={async () => {
        await copyText(text);
        setDone(true);
        clearTimeout(timer.current);
        timer.current = setTimeout(() => setDone(false), 1500);
      }}
    >
      {done ? "コピーした" : "コピー"}
    </button>
  );
}

export function CodeBlock({ code, lang }: { code: string; lang: string }) {
  return (
    <div className={s.codebox}>
      <pre className={s.code} data-lang={lang || undefined}>
        {code}
      </pre>
      <CopyButton text={code} className={s.copy} />
    </div>
  );
}
