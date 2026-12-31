/**
 * IME（日本語の変換）の途中のキーか。自前の keydown で Enter・矢印・Esc を扱う前に見る。
 * Safari は、確定の Enter の keydown より前に変換の終わりを伝えるので（WebKit bug 165004）、isComposing だけでは足りない。変換中は keyCode が 229 になる。
 * React では e.nativeEvent を渡す
 */
export const isComposing = (e: { isComposing?: boolean; keyCode?: number }): boolean => e.isComposing === true || e.keyCode === 229;
