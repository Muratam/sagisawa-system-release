import assert from "node:assert/strict";
import { it } from "node:test";
import { queryOfTarget, targetFromQuery } from "./place.ts";

const LINK = "00112233445566778899aabbccddeeff";

it("会話の URL は往復で変わらず、ほかのクエリを残し、前の版の印は外す", () => {
  for (const target of [{ host: "", conversation: null }, { host: "desktop-pc", conversation: null }, { host: "", conversation: { id: "C3", link: LINK } }, { host: "desktop-pc", conversation: { id: "AN1", link: LINK } }]) assert.deepEqual(targetFromQuery(queryOfTarget(target)), target);
  assert.equal(queryOfTarget({ host: "desktop-pc", conversation: { id: "C3", link: LINK } }, "?run=a&open=C1&link=x&shot=1"), `?on=desktop-pc&open=C3&link=${LINK}&shot=1`);
  assert.equal(queryOfTarget({ host: "", conversation: null }, "?open=C1"), "");
});

it("識別子の無い番号はどの会話とも一致させず、形の違うホストを自分のものとして開かない", () => {
  assert.deepEqual(targetFromQuery("?open=C3"), { host: "", conversation: { id: "C3", link: "" } });
  assert.deepEqual(targetFromQuery(`?open=C3&link=${LINK.toUpperCase()}`).conversation, { id: "C3", link: "" });
  for (const on of ["DESKTOP-PC", "a/b", "..", "x".repeat(33)]) assert.equal(targetFromQuery(`?on=${on}&open=C3&link=${LINK}`).host, "?");
  assert.equal(targetFromQuery("?open=evil").conversation, null);
});
