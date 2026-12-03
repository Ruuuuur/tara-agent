import assert from "node:assert/strict";
import { test } from "node:test";
import { conversationHref, experiencesHref, sessionFromSearch } from "../src/lib/conversation-location";
const id = "11111111-1111-4111-8111-111111111111";
test("management round trip preserves conversation identity", () => {
  const href = experiencesHref(id);
  const restored = sessionFromSearch(href.slice(href.indexOf("?")));
  assert.equal(restored, id);
  assert.equal(conversationHref(restored), `/?session_id=${id}`);
});
test("new conversation and invalid ids never reuse an old id or redirect elsewhere", () => {
  assert.equal(conversationHref(), "/");
  assert.equal(sessionFromSearch("?session_id=https://example.com"), undefined);
  assert.equal(conversationHref("bad"), "/");
});
