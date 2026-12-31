import assert from "node:assert/strict";
import { it } from "node:test";
import { fitsFileLimit, isImageCandidate } from "./attach.ts";

it("空ファイルと 200 MiB ちょうどは送れ、1 バイトでも超えたら断る", () => {
  const limit = 200 * 1024 * 1024;
  assert.equal(fitsFileLimit(0), true);
  assert.equal(fitsFileLimit(limit), true);
  assert.equal(fitsFileLimit(limit + 1), false);
});

it("対応する画像のうち空でなく 10 MiB 以下のものだけを画像として送る", () => {
  const size = 10 * 1024 * 1024;
  assert.equal(isImageCandidate({ type: "image/png", size }), true);
  assert.equal(isImageCandidate({ type: "image/png", size: size + 1 }), false);
  assert.equal(isImageCandidate({ type: "image/png", size: 0 }), false);
  assert.equal(isImageCandidate({ type: "", size }), false);
});
