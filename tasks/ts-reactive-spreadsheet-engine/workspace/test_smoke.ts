import test from "node:test";
import assert from "node:assert/strict";
import { Sheet } from "./src/index.ts";

test("literal cells retain their values", () => {
  const sheet = new Sheet();
  sheet.setCell("A1", 7);
  sheet.setCell("B1", "hello");
  assert.equal(sheet.getCell("A1"), 7);
  assert.equal(sheet.getCell("B1"), "hello");
  assert.equal(sheet.getCell("Z9"), null);
});

test("a simple sum updates after its input changes", () => {
  const sheet = new Sheet();
  sheet.setCell("A1", 2);
  sheet.setCell("B1", 3);
  sheet.setCell("C1", "=A1+B1");
  assert.equal(sheet.getCell("C1"), 5);
  sheet.setCell("A1", 4);
  assert.equal(sheet.getCell("C1"), 7);
});