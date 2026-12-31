import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { parseInline } from "./markdown.ts";

describe("インライン", () => {
  it("http(s) でないリンクは文字のまま（javascript: などをリンクにしない）", () => {
    assert.deepEqual(parseInline("[押す](javascript:alert(1))"), [{ t: "text", text: "[押す](javascript:alert(1))" }]);
    assert.deepEqual(parseInline("<script>alert(1)</script>"), [{ t: "text", text: "<script>alert(1)</script>" }]);
  });
});

