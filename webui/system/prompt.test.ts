import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { parseBody } from "./prompt.ts";

describe("起動時の指示文", () => {
  it("HTML とリンクは、文字のまま出す", () => {
    assert.deepEqual(parseBody("[文](https://example.com/) <img src=x>"), [{ k: "md", blocks: [{ k: "p", inl: [{ t: "text", text: "[文](https://example.com/)" }, { t: "text", text: " <img src=x>" }] }] }]);
  });
});
