import assert from "node:assert/strict";
import { test } from "node:test";
import { experienceCategory } from "../src/lib/experience-category";
test("three groups include legacy rejected records and exclude deleted records", () => {
  assert.equal(experienceCategory("active"), "active");
  assert.equal(experienceCategory("draft"), "draft");
  assert.equal(experienceCategory("disabled"), "disabled");
  assert.equal(experienceCategory("rejected"), "disabled");
  assert.equal(experienceCategory("deleted"), undefined);
});
