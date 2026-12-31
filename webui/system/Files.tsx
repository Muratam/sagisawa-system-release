/**
 * 会話のファイル。png・jpeg・gif・webp の画像は、見えたときに読んで縮小して出し、押すと拡大する。発言に付けた画像は枠もカードも無しで文の上に出す。
 * 「開く」は PDF だけ。中身は置いたページと同じ origin で開くことになるので、スクリプトの動く種類（HTML・SVG など）は開かせず、「ダウンロード」だけにする
 */
import { useEffect, useRef, useState } from "react";
import { ZoomDialog } from "./modal.tsx";
import { isImageCandidate } from "../core/attach.ts";
import { sizeText } from "../core/format.ts";
import type { FileInfo } from "../core/api.ts";
import { reasonOf, safeName } from "../core/files.ts";
import type { System } from "./parts.tsx";
import s from "./system.module.css";

type Load = System["readFile"];
/** 読めたが画像として開けない（理由は出さない） */
const BROKEN = "broken";

/** 画像だけを並べる */
export function Pictures({ files, load }: { files: readonly FileInfo[]; load: Load }) {
  const [zoom, setZoom] = useState("");
  const list = files.filter(isImageCandidate);
  if (!list.length) return null;
  return (
    <div className={s.imgs}>
      {list.map((f) => (
        <Picture key={f.id} file={f} load={load} onZoom={setZoom} />
      ))}
      {zoom ? <ZoomDialog url={zoom} onClose={() => setZoom("")} className={s.zoom} closeClassName={s.zoomClose} /> : null}
    </div>
  );
}

/** 画像でない添付のカード（発言の文の下） */
export const Others = ({ files, load }: { files: readonly FileInfo[]; load: Load }) => <Card files={files.filter((f) => !isImageCandidate(f))} load={load} />;

/** AI が渡したファイルのカード */
export function Card({ files, load }: { files: readonly FileInfo[]; load: Load }) {
  if (!files.length) return null;
  return (
    <div className={s.files}>
      <Pictures files={files} load={load} />
      {files.map((f) => (
        <FileRow key={f.id} file={f} load={load} />
      ))}
    </div>
  );
}

function Picture({ file, load, onZoom }: { file: FileInfo; load: Load; onZoom: (url: string) => void }) {
  const { id, size, type, name } = file;
  const box = useRef<HTMLDivElement>(null);
  const [url, setUrl] = useState("");
  const [bad, setBad] = useState("");
  useEffect(() => {
    if (!box.current) return;
    const stop = new AbortController();
    let made = "";
    const io = new IntersectionObserver(
      (seen) => {
        if (!seen.some((x) => x.isIntersecting)) return;
        io.disconnect();
        load({ id, size }, stop.signal).then(
          (parts) => {
            if (stop.signal.aborted) return;
            made = URL.createObjectURL(new Blob(parts, { type }));
            setUrl(made);
          },
          (e) => {
            if (!stop.signal.aborted) setBad(reasonOf(e));
          },
        );
      },
      { rootMargin: "300px" },
    );
    io.observe(box.current);
    return () => {
      io.disconnect();
      stop.abort();
      if (made) URL.revokeObjectURL(made);
    };
  }, [id, load, size, type]);
  return (
    <div ref={box}>
      {bad ? (
        <p className={`${s.file} ${s.fileGone}`}>
          <span className={s.fileName}>{safeName(name)}</span>
          <span className={s.fileSize}>{bad === BROKEN ? "出せない" : bad}</span>
        </p>
      ) : url ? (
        <button type="button" className={s.thumb} aria-label={`${safeName(name)} を大きく見る`} onClick={() => onZoom(url)}>
          <img src={url} alt="" onError={() => setBad(BROKEN)} />
        </button>
      ) : (
        <p className={s.note}>読み込み中…</p>
      )}
    </div>
  );
}

function FileRow({ file, load }: { file: FileInfo; load: Load }) {
  const [percent, setPercent] = useState<number | null>(null);
  const [bad, setBad] = useState("");
  const stop = useRef<AbortController | null>(null);
  useEffect(() => () => stop.current?.abort(), []);
  const name = safeName(file.name);
  const pdf = file.type === "application/pdf";
  const get = async (open: boolean) => {
    // 読み終えてからでは新しいタブを開けないので、押したときに開いておく
    const tab = open ? window.open("", "_blank") : null;
    if (tab) tab.opener = null;
    const mine = new AbortController();
    stop.current = mine;
    setBad("");
    setPercent(0);
    try {
      const parts = await load(file, mine.signal, (p) => {
        if (!mine.signal.aborted) setPercent(p);
      });
      if (mine.signal.aborted) return tab?.close();
      // ダウンロードでは種類を伝えず、ブラウザの中で開かせない
      const url = URL.createObjectURL(new Blob(parts, { type: open ? "application/pdf" : "application/octet-stream" }));
      if (open) {
        // 開いたタブで読み直せるように、URL はこのページを閉じるまで残す
        if (tab) tab.location.replace(url);
        else setBad("新しいタブを開けない");
        setPercent(null);
        return;
      }
      const a = document.createElement("a");
      a.href = url;
      a.download = name;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
    } catch (e) {
      tab?.close();
      if (!mine.signal.aborted) setBad(reasonOf(e));
    }
    if (!mine.signal.aborted) setPercent(null);
  };
  return (
    <div className={`${s.file}${file.ready ? "" : ` ${s.fileGone}`}`}>
      <span className={s.fileIcon}>{pdf ? "PDF" : isImageCandidate(file) ? "画像" : "ファイル"}</span>
      <bdi className={s.fileName} title={name}>
        {name}
      </bdi>
      <span className={s.fileSize}>{file.ready ? sizeText(file.size) : "無い"}</span>
      {!file.ready ? null : percent === null ? (
        <span className={s.fileActs}>
          {pdf ? (
            <button type="button" className={s.link} aria-label={`${name} を開く`} onClick={() => void get(true)}>
              開く
            </button>
          ) : null}
          <button type="button" className={s.link} aria-label={`${name} をダウンロード`} onClick={() => void get(false)}>
            ダウンロード
          </button>
        </span>
      ) : (
        <>
          <span className={s.fileSize}>{percent}%</span>
          <button
            type="button"
            className={s.link}
            aria-label={`${name} の受け取りをやめる`}
            onClick={() => {
              stop.current?.abort();
              setPercent(null);
            }}
          >
            やめる
          </button>
        </>
      )}
      {bad ? (
        <span className={s.fileBad} role="alert">
          受け取れなかった: {bad}
        </span>
      ) : null}
    </div>
  );
}
