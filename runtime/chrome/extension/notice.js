// ページがダイアログを出したことを、拡張（dialogs.js）に知らせる。デバッガーをつないでいなくても、種類と文が分かるように。
// 同じファイルを、Content Script とページの JavaScript の場所（MAIN）の両方に入れる。MAIN で呼び出しに気づき、Content Script が拡張へ送る。
// 出したときに種類と文を、閉じたときに null を送る。ページは偽の知らせも送れるので、応答に載せるほかには使わない。
{
  const NAME = "sagisawa-dialog";
  if (globalThis.chrome?.runtime?.id) {
    const tell = (dialog) => chrome.runtime?.id && chrome.runtime.sendMessage({ dialog }).catch(() => {});
    addEventListener(NAME, ({ detail }) => tell(detail));
    // 離れる確認が出たかは、ページからは分からない。出ると次の仕事が止まるので、すぐに null が届かないことで分かる。
    addEventListener("beforeunload", () => {
      tell({ type: "beforeunload", message: "" });
      const { port1, port2 } = new MessageChannel(); // 裏のタブではタイマーが遅れる。
      port1.onmessage = () => tell(null);
      port2.postMessage(null);
    });
  } else {
    const tell = (detail) => dispatchEvent(new CustomEvent(NAME, { detail }));
    for (const type of ["alert", "confirm", "prompt"]) {
      window[type] = new Proxy(window[type], {
        apply(original, self, given) {
          tell({ type, message: Object(given[0]) === given[0] ? "" : String(given[0] ?? "") });
          try {
            return Reflect.apply(original, self, given);
          } finally {
            tell(null);
          }
        },
      });
    }
  }
}
