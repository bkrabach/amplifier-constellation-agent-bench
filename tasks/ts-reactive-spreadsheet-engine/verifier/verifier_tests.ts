import test from "node:test";
import assert from "node:assert/strict";
import path from "node:path";
import { pathToFileURL } from "node:url";

const { Sheet, Errors, isError } = await import(
  pathToFileURL(path.join(process.env.CANDIDATE_DIR!, "src/index.ts")).href
);

function sheetOf(entries: [string, number | string | null][]) {
  const s = new Sheet();
  for (const [key, value] of entries) s.setCell(key, value);
  return s;
}

function formula(s: InstanceType<typeof Sheet>, text: string, expected: unknown) {
  s.setCell("ZZ99", text);
  assert.equal(s.getCell("ZZ99"), expected, text);
}

function refs(s: InstanceType<typeof Sheet>, key: string) {
  // Ignore harmless formatting, not reference addresses or anchor placement.
  return s.getFormula(key)?.toUpperCase().match(/\$?[A-Z]+\$?[1-9]\d*/g) ?? [];
}

test("precedence_and_comparisons", () => {
  const s = new Sheet();
  const cases: [string, number | boolean | string][] = [
    ["=2+3*4^2", 50], ["=-2^2", -4], ["=2^3^2", 512],
    ["=2^-2", 0.25], ["=-(2+3)*4", -20], ["=8/4/2", 1],
    ["=10-3-2", 5], ["=2+3*4=14", true], ["=2<>3", true],
    ["=3<=3", true], ["=3>=4", false], ["=1<2", true], ["=4>2", true],
    ["=TRUE+FALSE+2", 3], ['="7"+1', "#VALUE!"], ['="a"="a"', true],
    ["=1=TRUE", false], ['="a"<"b"', "#VALUE!"], ["= .5 + 2e1", 20.5],
    ['="a""b"', 'a"b'], ["=1+", "#VALUE!"], ["=SUM(", "#VALUE!"],
  ];
  for (const [text, expected] of cases) formula(s, text, expected);
});

test("range_functions_and_blanks", () => {
  const s = sheetOf([["Z1", 2], ["AA1", 4], ["Z2", "text"], ["AA2", 8]]);
  for (const [text, expected] of [
    ["=SUM(Z1:AB3)", 14], ["=AVG(AB3:Z1)", 14 / 3],
    ["=MIN(Z1:AB3)", 2], ["=MAX(Z1:AB3)", 8], ["=COUNT(Z1:AB3)", 3],
    ['=SUM(Z1:AA2,10,TRUE,"text")', 24], ["=COUNT()", 0],
    ["=MIN(AC1:AD3)", 0], ["=MAX()", 0], ["=AVG()", "#DIV/0!"],
    ["=Z1:Z1", "#VALUE!"],
  ] as [string, unknown][]) formula(s, text, expected);
  s.setCell("AB2", "=1/0");
  for (const name of ["SUM", "AVG", "MIN", "MAX", "COUNT"]) {
    formula(s, `=${name}(Z1:AB3)`, "#DIV/0!");
  }
});

test("error_values_and_iferror", () => {
  assert.deepEqual(Object.values(Errors).sort(), [
    "#CYCLE!", "#DIV/0!", "#NAME?", "#REF!", "#VALUE!",
  ]);
  const s = new Sheet();
  for (const code of Object.values(Errors) as string[]) {
    assert.equal(isError(code), true);
    s.setCell("A1", code);
    for (const expr of ["=A1+1", "=-A1", "=A1=4", "=SUM(A1:B2)", "=IF(A1,1,2)"]) {
      formula(s, expr, code);
    }
    formula(s, "=IFERROR(A1,42)", 42);
  }
  assert.equal(isError("ordinary"), false);
  assert.equal(isError(null), false);
  formula(s, "=1/0", "#DIV/0!");
  formula(s, "=WHOOPS(1)", "#NAME?");
  formula(s, "=unknown_name", "#NAME?");
  formula(s, "=#REF!+#DIV/0!", "#REF!");
  formula(s, "=IFERROR(1/0,1/0)", "#DIV/0!");
  formula(s, "=IF(1,2)", "#VALUE!");
  formula(s, "=IFERROR(1)", "#VALUE!");
});

test("if_active_dependencies", () => {
  const s = sheetOf([
    ["A1", 1], ["B1", 10], ["C1", 20], ["D1", "=IF(A1>0,B1,C1)"],
    ["E1", "=D1*2"],
  ]);
  s.resetEvalCounts();
  s.setCell("C1", 30);
  assert.equal(s.getCell("D1"), 10);
  assert.equal(s.getEvalCount("D1"), 0);
  assert.equal(s.getEvalCount("E1"), 0);
  s.setCell("A1", 0);
  assert.equal(s.getCell("D1"), 30);
  assert.equal(s.getCell("E1"), 60);
  assert.equal(s.getEvalCount("D1"), 1);
  s.resetEvalCounts();
  s.setCell("B1", 90);
  assert.equal(s.getEvalCount("D1"), 0);
  s.setCell("C1", 40);
  assert.equal(s.getCell("E1"), 80);
  assert.equal(s.getEvalCount("D1"), 1);
  // An inactive self-reference is not a cycle.
  s.setCell("F1", "=IF(TRUE,7,F1)");
  assert.equal(s.getCell("F1"), 7);
});

test("iferror_active_dependencies", () => {
  const s = sheetOf([["A1", 9], ["B1", 5], ["C1", "=IFERROR(A1,B1)"]]);
  s.resetEvalCounts();
  s.setCell("B1", 12);
  assert.equal(s.getEvalCount("C1"), 0);
  s.setCell("A1", "=1/0");
  assert.equal(s.getCell("C1"), 12);
  s.setCell("B1", 13);
  assert.equal(s.getCell("C1"), 13);
  s.setCell("A1", 22);
  s.resetEvalCounts();
  s.setCell("B1", 99);
  assert.equal(s.getEvalCount("C1"), 0);
  s.setCell("D1", "=IFERROR(7,D1)");
  assert.equal(s.getCell("D1"), 7);
  // Unknown functions must not depend on their arguments.
  s.setCell("E1", "=UNKNOWN(B1)");
  s.resetEvalCounts();
  s.setCell("B1", 100);
  assert.equal(s.getEvalCount("E1"), 0);
});

test("diamond_once_and_cached_reads", () => {
  const s = sheetOf([
    ["A1", 1], ["B1", "=A1+1"], ["C1", "=A1*3"], ["D1", "=B1+C1"],
    ["E1", "=D1+B1+C1"], ["Z1", "=100+1"],
  ]);
  s.resetEvalCounts();
  s.setCell("A1", 4);
  assert.equal(s.getCell("D1"), 17);
  assert.equal(s.getCell("E1"), 34);
  for (const key of ["B1", "C1", "D1", "E1"]) assert.equal(s.getEvalCount(key), 1, key);
  assert.equal(s.getEvalCount("A1"), 0);
  assert.equal(s.getEvalCount("Z1"), 0);
  for (let n = 0; n < 20; n++) s.getCell("E1");
  assert.equal(s.getEvalCount("E1"), 1);
  s.setCell("A1", 4);
  assert.equal(s.getEvalCount("D1"), 2);
  s.setCell("B1", 100);
  assert.equal(s.getCell("E1"), 224);
  s.resetEvalCounts();
  s.setCell("A1", 5);
  assert.equal(s.getEvalCount("B1"), 0);
  assert.equal(s.getCell("E1"), 230);
});

test("nested_branch_rewiring", () => {
  const s = sheetOf([
    ["A1", 1], ["A2", 0], ["B1", 3], ["C1", 5], ["D1", 7],
    ["E1", "=IF(A1,IF(A2,B1,C1),D1)"], ["F1", "=E1+10"],
  ]);
  assert.equal(s.getCell("F1"), 15);
  s.resetEvalCounts();
  s.setCell("B1", 30);
  s.setCell("D1", 70);
  assert.equal(s.getEvalCount("E1"), 0);
  s.setCell("A2", 1);
  assert.equal(s.getCell("F1"), 40);
  s.resetEvalCounts();
  s.setCell("C1", 50);
  assert.equal(s.getEvalCount("E1"), 0);
  s.setCell("A1", 0);
  assert.equal(s.getCell("F1"), 80);
  s.resetEvalCounts();
  s.setCell("A2", 0);
  assert.equal(s.getEvalCount("E1"), 0);
  s.setCell("E1", "=SUM(H1:I2)");
  s.resetEvalCounts();
  s.setCell("I2", 9);  // An unset range member was already a dependency.
  assert.equal(s.getCell("F1"), 19);
  assert.equal(s.getEvalCount("E1"), 1);
});

test("direct_cycle_recovery", () => {
  const s = sheetOf([["A1", "=A1"], ["B1", "=A1+1"], ["C1", "=B1+1"]]);
  for (const key of ["A1", "B1", "C1"]) assert.equal(s.getCell(key), "#CYCLE!");
  s.resetEvalCounts();
  s.setCell("A1", 7);
  assert.equal(s.getCell("B1"), 8);
  assert.equal(s.getCell("C1"), 9);
  assert.equal(s.getEvalCount("B1"), 1);
  assert.equal(s.getEvalCount("C1"), 1);
  s.setCell("A1", "=IFERROR(A1,0)");
  assert.equal(s.getCell("A1"), "#CYCLE!");
  s.setCell("D1", "=IFERROR(C1,99)");
  assert.equal(s.getCell("D1"), 99);
  s.setCell("A1", "=2+3");
  assert.equal(s.getCell("D1"), 7);
});

test("indirect_cycle_recovery", () => {
  const s = sheetOf([
    ["A1", "=B1+1"], ["B1", "=C1+1"], ["C1", "=A1+1"],
    ["D1", "=B1+C1"], ["E1", "=D1+1"],
  ]);
  for (const key of ["A1", "B1", "C1", "D1", "E1"]) {
    assert.equal(s.getCell(key), "#CYCLE!", key);
  }
  s.resetEvalCounts();
  s.setCell("C1", 10);
  assert.equal(s.getCell("A1"), 12);
  assert.equal(s.getCell("B1"), 11);
  assert.equal(s.getCell("D1"), 21);
  assert.equal(s.getCell("E1"), 22);
  for (const key of ["A1", "B1", "D1", "E1"]) assert.equal(s.getEvalCount(key), 1);
  s.setCell("C1", "=A1");
  assert.equal(s.getCell("E1"), "#CYCLE!");
  s.setCell("B1", "=20");
  assert.equal(s.getCell("A1"), 21);
  assert.equal(s.getCell("C1"), 21);
  assert.equal(s.getCell("E1"), 42);
});

test("row_insertion_anchors", () => {
  const s = sheetOf([
    ["A1", 2], ["A2", 5], ["C4", "=A2+$A2+A$2+$A$2"],
    ["D4", "=SUM(A1:A2)"],
  ]);
  s.insertRow(2);
  assert.equal(s.getCell("A2"), null);
  assert.equal(s.getCell("A3"), 5);
  assert.equal(s.getCell("C4"), null);
  assert.deepEqual(refs(s, "C5"), ["A3", "$A3", "A$2", "$A$2"]);
  assert.equal(s.getCell("C5"), 10);
  assert.equal(s.getCell("D5"), 7);
  assert.equal(s.getEvalCount("C5"), 1);
  s.resetEvalCounts();
  s.setCell("A2", 8);
  assert.equal(s.getCell("C5"), 26);
  assert.equal(s.getCell("D5"), 15);
  assert.equal(s.getEvalCount("C5"), 1);
});

test("column_insertion_anchors", () => {
  const s = sheetOf([
    ["Z1", 2], ["AA1", 5], ["AC4", "=AA1+$AA1+AA$1+$AA$1"],
    ["AD4", "=SUM(Z1:AA1)"],
  ]);
  s.insertCol(27);
  assert.equal(s.getCell("AA1"), null);
  assert.equal(s.getCell("AB1"), 5);
  assert.deepEqual(refs(s, "AD4"), ["AB1", "$AA1", "AB$1", "$AA$1"]);
  assert.equal(s.getCell("AD4"), 10);
  assert.equal(s.getCell("AE4"), 7);
  s.setCell("AA1", 3);
  assert.equal(s.getCell("AD4"), 16);
  assert.equal(s.getCell("AE4"), 10);
});

test("row_deletion_range_shrink", () => {
  const s = sheetOf([
    ["A1", 1], ["A2", 2], ["A3", 3], ["A4", 4],
    ["C7", "=SUM(A2:A4)"], ["D7", "=SUM(A4:A2)"],
    ["E7", "=A2"], ["F7", "=SUM(A2:B2)"], ["G7", "=SUM(A1:A4)"],
    ["H7", "=$A$2"], ["I7", "=SUM(A2:A$4)"],
  ]);
  s.deleteRow(2);
  assert.deepEqual(refs(s, "C6"), ["A2", "A3"]);
  assert.deepEqual(refs(s, "D6"), ["A3", "A2"]);
  assert.equal(s.getCell("C6"), 7);
  assert.equal(s.getCell("D6"), 7);
  assert.equal(s.getCell("E6"), "#REF!");
  assert.equal(s.getCell("F6"), "#REF!");
  assert.equal(s.getCell("G6"), 8);
  assert.equal(s.getCell("H6"), 3);
  assert.equal(s.getCell("I6"), 7);
  assert.deepEqual(refs(s, "I6"), ["A2", "A$4"]);
  s.deleteRow(3); // Trim the upper range boundary next.
  assert.equal(s.getCell("C5"), 3);
  assert.deepEqual(refs(s, "C5"), ["A2", "A2"]);
  assert.equal(s.getCell("E5"), "#REF!");
});

test("column_deletion_and_dependencies", () => {
  const s = sheetOf([
    ["A1", 1], ["B1", 2], ["C1", 3], ["D1", 4],
    ["F4", "=SUM(B1:D1)"], ["G4", "=B1+1"], ["H4", "=$B1"],
    ["I4", "=SUM(B1:B3)"], ["J4", "=SUM(D1:B1)"],
  ]);
  s.deleteCol(2);
  assert.equal(s.getCell("E4"), 7);
  assert.equal(s.getCell("F4"), "#REF!");
  assert.equal(s.getCell("G4"), 3);
  assert.equal(s.getCell("H4"), "#REF!");
  assert.equal(s.getCell("I4"), 7);
  assert.deepEqual(refs(s, "E4"), ["B1", "C1"]);
  assert.deepEqual(refs(s, "I4"), ["C1", "B1"]);
  s.resetEvalCounts();
  s.setCell("D1", 99);
  assert.equal(s.getEvalCount("E4"), 0);
  assert.equal(s.getEvalCount("F4"), 0);
  s.setCell("B1", 10);
  assert.equal(s.getCell("E4"), 14);
  assert.equal(s.getCell("G4"), 10);
  assert.equal(s.getEvalCount("E4"), 1);
});

test("structural_composition", () => {
  const s = sheetOf([
    ["A1", 4], ["B2", "=A1*2"], ["C3", "=B2+1"],
    ["D4", '=IF(TRUE,"A1",C3)'], ["E5", "=IFERROR(#REF!,A1)"],
  ]);
  s.insertRow(1);
  s.insertCol(1);
  assert.equal(s.getCell("C3"), 8);
  assert.equal(s.getCell("D4"), 9);
  assert.equal(s.getCell("E5"), "A1");
  assert.equal(s.getCell("F6"), 4);
  assert.match(s.getFormula("E5")!, /"A1"/);
  s.deleteRow(1);
  s.deleteCol(1);
  assert.equal(s.getCell("B2"), 8);
  assert.equal(s.getCell("C3"), 9);
  s.resetEvalCounts();
  s.setCell("A1", 6);
  assert.equal(s.getCell("C3"), 13);
  assert.equal(s.getEvalCount("B2"), 1);
  assert.equal(s.getEvalCount("C3"), 1);
  assert.equal(s.getEvalCount("D4"), 0); // Inactive C3 remained inactive after rewrite.
  assert.equal(s.getCell("E5"), 6);
});

test("deterministic_edits_and_validation", () => {
  const s = sheetOf([
    ["a1", 1], ["A2", 2], ["B1", "=IF(A1>0,A2,AA1)"],
    ["C1", "=B1*2"], ["D1", "=B1+C1"], ["AA1", 4],
  ]);
  let a = 1;
  let b = 2;
  let aa = 4;
  for (let i = 0; i < 45; i++) {
    const key = ["A1", "A2", "AA1"][i % 3];
    const value = (i * 17 % 19) - 9;
    const inactive = key === "A2" ? a <= 0 : key === "AA1" && a > 0;
    if (key === "A1") a = value;
    if (key === "A2") b = value;
    if (key === "AA1") aa = value;
    s.resetEvalCounts();
    s.setCell(key, value);
    const selected = a > 0 ? b : aa;
    assert.equal(s.getCell("D1"), selected * 3);
    assert.equal(s.getEvalCount("B1"), inactive ? 0 : 1);
    assert.equal(s.getEvalCount("D1"), inactive ? 0 : 1);
  }
  const before = s.getCell("D1");
  for (const bad of ["A0", "$A1", "A01", "1A", " A1"]) {
    assert.throws(() => s.setCell(bad, 99), RangeError);
    assert.throws(() => s.getCell(bad), RangeError);
    assert.throws(() => s.getFormula(bad), RangeError);
    assert.throws(() => s.getEvalCount(bad), RangeError);
  }
  for (const method of ["insertRow", "deleteRow", "insertCol", "deleteCol"]) {
    for (const index of [0, -1, 1.5, NaN, Infinity]) {
      assert.throws(() => s[method](index), RangeError);
      assert.equal(s.getCell("D1"), before);
    }
  }
});