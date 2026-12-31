// 認証情報らしい値を *** に伏せる。ページの中（elements.js・page.js）と拡張（pages.js・tabs.js・turns.js）の両方が使う。

// 文の中の「名前=値」。題名のないページでは、Chrome が URL を題名にするので、題名にも使う。
// 名前の先頭からだけ探す。途中からも探すと、「=」のない長い文で、長さの 2 乗の時間がかかる。
globalThis.maskText = (text) => text.replace(/(?<![^?&#=;/\s])([^?&#=;/\s]+)=([^&#;\s]+)/g, (all, key) => (secretName(key) ? `${key}=***` : all));

globalThis.secretName = (key) =>
  /^(.*[_-])?(token|secret|passw(or)?d|passwd|pwd|session(_?id)?|sid|auth|authorization|cookie|signature|sig|code|otp|ticket|api_?key|credentials?)$/i.test(key.replace(/([a-z])([A-Z])/g, "$1_$2"));

// 入力欄の名前や、prompt の文が、秘密を求めているか。
globalThis.secretLabel = (text) => /passw|pwd|passcode|secret|token|otp|one-time|cvv|cvc|csc|cc-(?!name)|card.?(num|no)|暗証|パスワード|カード番号|セキュリティコード|認証コード|確認コード/i.test(text);

globalThis.maskAddress = (value, base) => {
  const url = URL.parse(value, base);
  if (!url || !/^https?:$/.test(url.protocol)) return url ? url.protocol : "";
  return url.origin + url.pathname + maskText(url.search) + maskText(url.hash);
};
