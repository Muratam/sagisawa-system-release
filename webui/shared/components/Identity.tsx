import agy from "../icons/agy.webp";
import claude from "../icons/claude.png";
import codex from "../icons/codex.png";
import user from "../icons/user.png";
import { TEXTS } from "../texts.ts";
import s from "./Identity.module.css";
import { Lamp, type Tone } from "./Status.tsx";

/** ホストの名前と接続の状態。word は名前の右に出す様子、why はなぞったときの詳しい理由 */
export function HostName({ name, tone, word, why }: { name: string; tone: Tone; word?: string; why?: string }) {
  const title = [word ? `${name}（${word}）` : name, why].filter(Boolean).join("\n");
  return (
    <span className={s.host} title={title}>
      <Lamp tone={tone} />
      <span className={s.name}>{name}</span>
      {word ? <span className={s.word}>{word}</span> : tone === "bad" ? <span className="sr-only">（{TEXTS.alert.bad}）</span> : null}
    </span>
  );
}

/** 一覧の行に付ける、ホストの印。down は接続が切れているか。name が "" なら、印の要らないホスト（自分）なので出さない */
export const HostTag = ({ name, down = false }: { name: string; down?: boolean }) =>
  name ? (
  <span className={s.tag} data-down={down || undefined} title={down ? `${name}（${TEXTS.down}）` : name}>
    {name}
  </span>
  ) : null;

const FACES: Readonly<Record<string, string>> = { claude, codex, agy };

/** AI の顔。provider はランタイムの API の値で、知らないものは頭文字で出す。読み上げないので、名前は隣に書く。className で大きさを決めてもよい */
export const AgentFace = ({ provider, size = 22, className }: { provider: string; size?: number; className?: string }) =>
  Object.hasOwn(FACES, provider) ? (
    <img className={className ? `${s.face} ${className}` : s.face} src={FACES[provider]} alt="" width={size} height={size} decoding="async" />
  ) : (
    <span className={className ? `${s.face} ${className}` : s.face} style={className ? undefined : { width: size, height: size, fontSize: size * 0.5 }} aria-hidden>
      {provider.charAt(0).toUpperCase()}
    </span>
  );

/** ユーザーかパートナーの画像の顔。大きさと切り抜きは className で決める */
export const Photo = ({ src, className }: { src: string; className: string }) => <img className={className} src={src} alt="" width={30} height={30} decoding="async" />;

/** ユーザーの顔。icon が "" なら本の絵 */
export const UserFace = ({ icon, className }: { icon: string; className: string }) => (icon ? <Photo src={icon} className={className} /> : <Photo src={user} className={`${s.face} ${className}`} />);
