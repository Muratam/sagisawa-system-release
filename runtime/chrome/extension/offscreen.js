// タブの映像と音の取得と、合成ホストへの送信（Offscreen Document）。Service Worker では取得も WebRTC も使えないので、ここで行う。
//
// 何を取得するかは stream.js が決める。いつも全部（wanted）を渡してくるので、ここはそれに合わせ、今の様子を返すだけ。様子が変わったら知らせる。
// 同じタブを複数の合成ホストへ送るときも、取得は 1 つを分け合う。Chrome は、1 つのタブを同時に 1 回しか取得させないため。

// 映像の 1 秒あたりの量。任せると上は 2.5 Mbps で、合成ホストが受信の様子（transport-cc）を返さなければ 0.5 Mbps ほどに留まる。家の中を流れる映像なので、下も決める。
const MOST = 10_000_000; // bps
const LEAST = 3000; // kbps
const GATHER = 3000; // 候補を集める時間の上限
const PATIENCE = 5000; // 途切れてから、つなぎ直すまで
const SLOWEST = 30000; // つなぎ直す間隔の上限

const PACE = 30; // 確かめる間隔の下限。音は 10 ミリ秒ごとに届くので、まとめて確かめる。その分だけ遅れる。
const SLOW = 2; // 動きのないページでも取り直す、1 秒あたりのコマ数。送り始めたときと、後から見始めた人に、今の絵が届くように。

const captures = new Map(); // Chrome でのタブの番号 → Capture
const links = new Map(); // key → 合成ホストとの接続

const tell = () => chrome.runtime.sendMessage({ streams: "changed" }).catch(() => {});

// rtx は、届かなかった映像の再送用。ないと、損失のたびにキーフレームを送り直すことになる。
const CODECS = { video: ["video/h264", "video/rtx"], audio: ["audio/opus"] };
const codecsOf = (kind) => RTCRtpSender.getCapabilities(kind).codecs.filter(({ mimeType }) => CODECS[kind].includes(mimeType.toLowerCase()));

const gathered = (connection) => new Promise((resolve) => {
  const check = () => connection.iceGatheringState === "complete" && resolve();
  connection.addEventListener("icegatheringstatechange", check);
  setTimeout(resolve, GATHER);
  check();
});

// 下限は、相手の SDP の映像の形式に書き足して、Chrome に伝えるしかない。
const floored = (sdp) => sdp.replace(/a=fmtp:\d+ [^\r\n]*profile-level-id[^\r\n]*/g, `$&;x-google-min-bitrate=${LEAST}`);

let black = null; // 最後に使った大きさの、黒い絵

function blacken(width, height, timestamp) {
  if (black?.displayWidth !== width || black.displayHeight !== height) {
    black?.close();
    const canvas = new OffscreenCanvas(width, height);
    canvas.getContext("2d", { alpha: false }); // 透明でない canvas は、初めから黒い。
    black = new VideoFrame(canvas, { timestamp: 0 });
  }
  return new VideoFrame(black, { timestamp });
}

// data の代わりに出す、同じ時刻の黒い絵か無音。data は閉じる。
function blank(data) {
  const { timestamp } = data;
  let made;
  if (data instanceof VideoFrame) {
    made = blacken(data.displayWidth, data.displayHeight, timestamp);
  } else {
    const { sampleRate, numberOfFrames, numberOfChannels } = data;
    made = new AudioData({ format: "f32-planar", sampleRate, numberOfFrames, numberOfChannels, timestamp, data: new Float32Array(numberOfFrames * numberOfChannels) });
  }
  data.close();
  return made;
}

// 1 つのタブの取得。取ったままの映像と音（raw）は外に出さず、届いた後で、今のページが読んでよいと確かめられた分だけを stream に流す。ほかは黒い絵と無音に替えて流すので、前の絵は残らず、接続も続く。
//
// 読んでよくないページに移った知らせは、そのページの最初のコマより後に届くことがある。知らせを待って止めると漏れるので、届いた分ごとに、stream.js に今のページを聞く。
// 前に聞いたときのページも今のページも読んでよく、間にほかのページがなければ、その間に撮れたものは、すべて読んでよい。
class Capture {
  constructor(tab, raw) {
    this.tab = tab;
    this.raw = raw;
    this.page = null; // 最後に聞いたときのページ（stream.js の inspect が返すもの）。読んではいけないか、まだ聞いていなければ null
    this.checked = Promise.resolve(); // 最後に始めた確かめ
    this.next = null; // まだ始めていない確かめ
    this.began = 0; // 最後に始めた時刻
    this.darken = () => {}; // 今すぐ黒い絵を出す。映像が届くたびに、その大きさと時刻に合わせて入れ替える。
    this.drawn = 0; // 最後に映像が届いたか、黒い絵を出した時刻
    this.stream = new MediaStream(raw.getTracks().map((track) => this.filter(track)));
  }

  // これから始める確かめの結果。真なら、今までに届いた分を出してよい。
  confirm() {
    return (this.next ??= this.checked = this.checked.then(async () => {
      await new Promise((resolve) => setTimeout(resolve, Math.max(0, this.began + PACE - performance.now())));
      this.next = null;
      this.began = performance.now();
      return this.check();
    }));
  }

  async check() {
    const before = this.page;
    const now = (await chrome.runtime.sendMessage({ inspect: { tab: this.tab, opening: !before } }).catch(() => null)) ?? null;
    const sure = now !== null && before !== null && now.count - before.count === (now.documentId === before.documentId ? 0 : 1);
    this.page = sure || !before ? now : null; // 間にほかのページがあったかもしれなければ、始めからやり直す。
    if (before && !this.page) this.darken(); // 次のページが描かれるまで、Chrome は何秒もコマを出さないことがある。音は届き続けるので、ここで前の絵を消す。
    return sure;
  }

  async send(data, writer) {
    const sure = await this.confirm();
    await writer.write(sure ? data : blank(data)).catch(() => {}); // 取得をやめた後
  }

  filter(track) {
    const out = new MediaStreamTrackGenerator({ kind: track.kind });
    const writer = out.writable.getWriter();
    const reader = new MediaStreamTrackProcessor({ track }).readable.getReader();
    if (track.kind === "video") out.contentHint = "motion"; // 細かさより、動きの滑らかさを保つ。
    const pump = async () => {
      for (let each; !(each = await reader.read()).done; ) {
        if (track.kind === "video") {
          const { displayWidth, displayHeight, timestamp } = each.value;
          const ahead = timestamp - performance.now() * 1000;
          this.drawn = performance.now();
          this.darken = () => {
            this.drawn = performance.now();
            writer.write(blacken(displayWidth, displayHeight, Math.round(ahead + this.drawn * 1000))).catch(() => {});
          };
        }
        if (this.page) {
          this.send(each.value, writer);
          continue;
        }
        this.confirm();
        if (performance.now() - this.drawn > 1000 / SLOW) this.darken(); // 1 つだけだと、圧縮や通信で落ちたときに、前の絵が残る。
        writer.write(blank(each.value)).catch(() => {}); // 待たせて溜めると、取得が止まる。
      }
    };
    pump();
    return out;
  }

  stop() {
    for (const track of [...this.raw.getTracks(), ...this.stream.getTracks()]) track.stop();
  }
}

// 1 つの key の接続。切れたら、取得は続けたまま、新しい id の offer でつなぎ直す。
class Link {
  constructor(stream, wanted) {
    this.stream = stream;
    this.wanted = wanted;
    this.lost = false; // 一度切れて、まだつながっていない。
    this.failures = 0;
    this.dial();
  }

  async dial() {
    this.hangUp();
    const connection = (this.connection = new RTCPeerConnection({ iceServers: this.wanted.ice }));
    this.offer = this.used = null;
    connection.addEventListener("connectionstatechange", () => connection === this.connection && this.watch(connection.connectionState));
    for (const track of this.stream.getTracks()) {
      const transceiver = connection.addTransceiver(track, { direction: "sendonly", streams: [this.stream] });
      transceiver.setCodecPreferences(codecsOf(track.kind));
      if (track.kind === "video") this.video = transceiver.sender;
    }
    await this.limit();
    await connection.setLocalDescription();
    await gathered(connection);
    if (connection !== this.connection) return;
    this.offer = { id: crypto.randomUUID().replaceAll("-", ""), sdp: connection.localDescription.sdp };
    tell();
  }

  watch(state) {
    clearTimeout(this.timer);
    if (state === "connected") {
      this.lost = false;
      this.failures = 0;
      tell();
    } else if (state === "failed") {
      this.redial(Math.min(1000 * 2 ** this.failures++, SLOWEST));
    } else if (state === "disconnected") {
      this.redial(PATIENCE);
    }
  }

  redial(wait) {
    this.lost = true;
    this.timer = setTimeout(() => this.dial(), wait);
    tell();
  }

  // 大きさとコマ数の上限。取得のほうを後から狭めると、縮まずに切り抜かれるので、送るほうで縮める。
  async limit() {
    const { width, height, fps } = this.wanted.video;
    const given = this.video.getParameters();
    given.degradationPreference = "maintain-resolution"; // 任せると、つなぎ始めに縮めたまま、なかなか戻らない。
    Object.assign(given.encodings[0], { maxBitrate: MOST, maxFramerate: fps, scaleResolutionDownTo: { maxWidth: width, maxHeight: height } });
    await this.video.setParameters(given);
  }

  // 上限や answer が変わったかもしれない。
  async hear(wanted) {
    const limited = JSON.stringify(wanted.video) !== JSON.stringify(this.wanted.video);
    this.wanted = wanted;
    const { offer, connection } = this;
    const { answer } = wanted;
    if (offer && answer?.id === offer.id && answer.sdp !== this.used) {
      if (this.used) return this.dial(); // 合成ホストが受け口を作り直した。
      this.used = answer.sdp;
      await connection.setRemoteDescription({ type: "answer", sdp: floored(answer.sdp) }).catch(() => connection === this.connection && this.watch("failed"));
    }
    if (limited) await this.limit();
  }

  hangUp() {
    clearTimeout(this.timer);
    this.connection?.close();
    this.connection = null;
  }
}

function release(tab) {
  captures.get(tab)?.stop();
  captures.delete(tab);
  for (const [key, link] of links) if (link.wanted.tab === tab) drop(key);
}

function drop(key) {
  links.get(key).hangUp();
  links.delete(key);
}

// wanted は、送る { key, tab, video, answer, ice } の一覧。まだ取得していないタブの分は飛ばす。
function follow(wanted) {
  for (const key of [...links.keys()]) if (!wanted.some((each) => each.key === key)) drop(key);
  for (const tab of [...captures.keys()]) if (!wanted.some((each) => each.tab === tab)) release(tab);
  for (const each of wanted.filter(({ tab }) => captures.has(tab))) {
    const link = links.get(each.key);
    if (link) link.hear(each);
    else links.set(each.key, new Link(captures.get(each.tab).stream, each));
  }
  return { tabs: [...captures.keys()], links: Object.fromEntries([...links].map(([key, { offer, lost }]) => [key, { offer, lost }])) };
}

// id は、stream.js が getMediaStreamId で得たもの。数秒で切れ、1 回しか使えない。
async function capture({ tab, id, video }) {
  const source = { chromeMediaSource: "tab", chromeMediaSourceId: id };
  // 最小も書くと、タブと同じ縦横比で届く。書かないと、上限と同じ大きさに黒い帯で合わせられる。
  const size = { minWidth: 16, minHeight: 16, maxWidth: video.width, maxHeight: video.height, minFrameRate: SLOW, maxFrameRate: video.fps };
  const stream = await navigator.mediaDevices.getUserMedia({ audio: { mandatory: source }, video: { mandatory: { ...source, ...size } } });
  const found = new Capture(tab, stream);
  captures.set(tab, found);
  for (const track of stream.getTracks()) track.addEventListener("ended", () => captures.get(tab) === found && (release(tab), tell())); // タブが閉じたか、配信できないページに移った。
}

chrome.runtime.onMessage.addListener(({ follow: wanted, capture: asked }, _, reply) => {
  if (wanted) return void reply(follow(wanted));
  if (!asked) return;
  capture(asked).then(() => reply({}), (error) => reply({ error: String(error) }));
  return true;
});
