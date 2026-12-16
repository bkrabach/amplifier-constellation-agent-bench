"""Known-good native-TS overlays; the protected package and smoke are untouched."""

REFERENCE_FILES: dict[str, str] = {
    "src/parser.ts": r'''import type { Expr } from "./ast.ts";
import { parseRef } from "./cell_ref.ts";
import { Errors } from "./errors.ts";
import type { Token } from "./lexer.ts";
import { tokenize } from "./lexer.ts";

class Parser {
  tokens: Token[];
  at = 0;

  constructor(source: string) {
    this.tokens = tokenize(source);
  }

  peek(): Token { return this.tokens[this.at]; }
  take(): Token { return this.tokens[this.at++]; }

  accept(text: string): boolean {
    if (this.peek().text !== text) return false;
    this.at++;
    return true;
  }

  expect(text: string): void {
    if (!this.accept(text)) throw new SyntaxError(`Expected ${text}`);
  }

  comparison(): Expr {
    let left = this.additive();
    while (["=", "<>", "<", "<=", ">", ">="].includes(this.peek().text)) {
      left = { kind: "binary", op: this.take().text, left, right: this.additive() };
    }
    return left;
  }

  additive(): Expr {
    let left = this.product();
    while (["+", "-"].includes(this.peek().text)) {
      left = { kind: "binary", op: this.take().text, left, right: this.product() };
    }
    return left;
  }

  product(): Expr {
    let left = this.unary();
    while (["*", "/"].includes(this.peek().text)) {
      left = { kind: "binary", op: this.take().text, left, right: this.unary() };
    }
    return left;
  }

  unary(): Expr {
    if (["+", "-"].includes(this.peek().text)) {
      return { kind: "unary", op: this.take().text, expr: this.unary() };
    }
    return this.power();
  }

  power(): Expr {
    const left = this.primary();
    if (!this.accept("^")) return left;
    // Recursing through unary handles both right associativity and 2^-2.
    return { kind: "binary", op: "^", left, right: this.unary() };
  }

  primary(): Expr {
    const token = this.take();
    if (token.kind === "number") return { kind: "literal", value: Number(token.text) };
    if (token.kind === "string" || token.kind === "error") {
      return { kind: "literal", value: token.text };
    }
    if (token.kind === "ref") {
      const start = parseRef(token.text);
      if (!this.accept(":")) return { kind: "ref", ref: start };
      const end = this.take();
      if (end.kind !== "ref") throw new SyntaxError("Expected range end");
      return { kind: "range", start, end: parseRef(end.text) };
    }
    if (token.text === "(") {
      const expr = this.comparison();
      this.expect(")");
      return expr;
    }
    if (token.kind === "name") {
      if (token.text === "TRUE" || token.text === "FALSE") {
        return { kind: "literal", value: token.text === "TRUE" };
      }
      if (!this.accept("(")) return { kind: "literal", value: Errors.NAME };
      const args: Expr[] = [];
      if (!this.accept(")")) {
        do { args.push(this.comparison()); } while (this.accept(","));
        this.expect(")");
      }
      return { kind: "call", name: token.text, args };
    }
    throw new SyntaxError("Expected expression");
  }
}

export function parseFormula(formula: string): Expr {
  if (!formula.startsWith("=")) throw new SyntaxError("Formula starts with =");
  const parser = new Parser(formula.slice(1));
  const expr = parser.comparison();
  if (parser.peek().kind !== "end") throw new SyntaxError("Trailing input");
  return expr;
}
''',
    "src/evaluator.ts": r'''import type { Expr } from "./ast.ts";
import { address } from "./cell_ref.ts";
import type { CellValue } from "./errors.ts";
import { Errors, isError, numeric, truth } from "./errors.ts";
import { rangeAddresses } from "./ranges.ts";

type Value = CellValue | CellValue[];
export type Reader = (key: string) => CellValue;

function scalar(value: Value): CellValue {
  return Array.isArray(value) ? Errors.VALUE : value;
}

function binary(op: string, left: CellValue, right: CellValue): CellValue {
  if (isError(left)) return left;
  if (isError(right)) return right;
  if (["=", "<>", "<", "<=", ">", ">="].includes(op)) {
    if (op === "=") return left === right;
    if (op === "<>") return left !== right;
    if (typeof left !== "number" || typeof right !== "number") return Errors.VALUE;
    if (op === "<") return left < right;
    if (op === "<=") return left <= right;
    if (op === ">") return left > right;
    return left >= right;
  }
  const a = numeric(left);
  const b = numeric(right);
  if (isError(a)) return a;
  if (isError(b)) return b;
  let result: number;
  switch (op) {
    case "+": result = a + b; break;
    case "-": result = a - b; break;
    case "*": result = a * b; break;
    case "/":
      if (b === 0) return Errors.DIV0;
      result = a / b;
      break;
    case "^": result = a ** b; break;
    default: return Errors.VALUE;
  }
  return Number.isFinite(result) ? result : Errors.VALUE;
}

function aggregate(name: string, values: Value[]): CellValue {
  const flattened: CellValue[] = values.flat();
  const error = flattened.find(isError);
  if (error !== undefined) return error;
  const numbers = flattened.filter((v): v is number => typeof v === "number");
  if (name === "COUNT") return numbers.length;
  if (name === "SUM") return numbers.reduce((sum, n) => sum + n, 0);
  if (numbers.length === 0) return name === "AVG" ? Errors.DIV0 : 0;
  if (name === "AVG") return numbers.reduce((sum, n) => sum + n, 0) / numbers.length;
  return name === "MIN" ? Math.min(...numbers) : Math.max(...numbers);
}

export function evaluate(expr: Expr, read: Reader): Value {
  switch (expr.kind) {
    case "literal": return expr.value;
    case "ref": return read(address(expr.ref));
    case "range": return rangeAddresses(expr.start, expr.end).map(read);
    case "unary": {
      const n = numeric(scalar(evaluate(expr.expr, read)));
      return isError(n) ? n : expr.op === "-" ? -n : n;
    }
    case "binary":
      return binary(expr.op, scalar(evaluate(expr.left, read)), scalar(evaluate(expr.right, read)));
    case "call": {
      const args = expr.args;
      if (expr.name === "IF") {
        if (args.length !== 3) return Errors.VALUE;
        const condition = truth(scalar(evaluate(args[0], read)));
        if (isError(condition)) return condition;
        return scalar(evaluate(args[condition ? 1 : 2], read));
      }
      if (expr.name === "IFERROR") {
        if (args.length !== 2) return Errors.VALUE;
        const first = scalar(evaluate(args[0], read));
        return isError(first) ? scalar(evaluate(args[1], read)) : first;
      }
      if (["SUM", "AVG", "MIN", "MAX", "COUNT"].includes(expr.name)) {
        return aggregate(expr.name, args.map(arg => evaluate(arg, read)));
      }
      return Errors.NAME;
    }
  }
}

export function evaluateCell(expr: Expr, read: Reader): CellValue {
  return scalar(evaluate(expr, read));
}
''',
    "src/rewrite.ts": r'''import type { Expr } from "./ast.ts";
import { printExpr } from "./ast.ts";
import type { CellRef, StructuralEdit } from "./cell_ref.ts";
import { Errors } from "./errors.ts";
import { parseFormula } from "./parser.ts";

function anchored(ref: CellRef, edit: StructuralEdit): boolean {
  return edit.axis === "row" ? ref.absRow : ref.absCol;
}

function shifted(ref: CellRef, edit: StructuralEdit): CellRef | null {
  const out = { ...ref };
  if (anchored(out, edit)) return out;
  const n = out[edit.axis];
  if (edit.remove && n === edit.index) return null;
  if (n >= edit.index) out[edit.axis] += edit.remove ? -1 : 1;
  return out;
}

function rangeEndpoint(ref: CellRef, other: CellRef, edit: StructuralEdit): CellRef {
  if (anchored(ref, edit)) return { ...ref };
  const n = ref[edit.axis];
  if (edit.remove && n === edit.index) {
    const out = { ...ref };
    // Keep the lower boundary, shrink the higher boundary, retain orientation.
    out[edit.axis] = other[edit.axis] >= n ? n : n - 1;
    return out;
  }
  return shifted(ref, edit)!;
}

function rewrite(expr: Expr, edit: StructuralEdit): Expr {
  switch (expr.kind) {
    case "literal": return expr;
    case "ref": {
      const ref = shifted(expr.ref, edit);
      return ref ? { kind: "ref", ref } : { kind: "literal", value: Errors.REF };
    }
    case "range": {
      const { start, end } = expr;
      const collapsed = edit.remove
        && start[edit.axis] === edit.index && end[edit.axis] === edit.index
        && !anchored(start, edit) && !anchored(end, edit);
      if (collapsed) return { kind: "literal", value: Errors.REF };
      return {
        kind: "range",
        start: rangeEndpoint(start, end, edit),
        end: rangeEndpoint(end, start, edit),
      };
    }
    case "unary": return { ...expr, expr: rewrite(expr.expr, edit) };
    case "binary":
      return { ...expr, left: rewrite(expr.left, edit), right: rewrite(expr.right, edit) };
    case "call": return { ...expr, args: expr.args.map(arg => rewrite(arg, edit)) };
  }
}

export function rewriteFormula(formula: string, edit: StructuralEdit): string {
  try {
    return `=${printExpr(rewrite(parseFormula(formula), edit))}`;
  } catch {
    return formula;
  }
}
''',
    "src/sheet.ts": r'''import type { Expr } from "./ast.ts";
import type { StructuralEdit } from "./cell_ref.ts";
import { moveCell, normalizeAddress } from "./cell_ref.ts";
import type { CellInput, CellValue } from "./errors.ts";
import { Errors } from "./errors.ts";
import { evaluateCell } from "./evaluator.ts";
import { DependencyGraph } from "./graph.ts";
import { parseFormula } from "./parser.ts";
import { rewriteFormula } from "./rewrite.ts";

interface Cell {
  input: CellInput;
  expr: Expr | null;
}

function makeCell(input: CellInput): Cell {
  if (typeof input !== "string" || !input.startsWith("=")) return { input, expr: null };
  try {
    return { input, expr: parseFormula(input) };
  } catch {
    return { input, expr: { kind: "literal", value: Errors.VALUE } };
  }
}

export class Sheet {
  private cells = new Map<string, Cell>();
  private cache = new Map<string, CellValue>();
  private graph = new DependencyGraph();
  private counts = new Map<string, number>();
  private dirty = new Set<string>();
  private stack: string[] = [];
  private cycles = new Set<string>();

  setCell(address: string, input: CellInput): void {
    const key = normalizeAddress(address);
    this.dirty = this.graph.affected(key);
    this.cells.set(key, makeCell(input));
    this.recalculate();
  }

  getCell(address: string): CellValue {
    return this.cache.get(normalizeAddress(address)) ?? null;
  }

  getFormula(address: string): string | null {
    const input = this.cells.get(normalizeAddress(address))?.input;
    return typeof input === "string" && input.startsWith("=") ? input : null;
  }

  getEvalCount(address: string): number {
    return this.counts.get(normalizeAddress(address)) ?? 0;
  }

  resetEvalCounts(): void {
    this.counts.clear();
  }

  insertRow(index: number): void { this.structural({ axis: "row", index, remove: false }); }
  deleteRow(index: number): void { this.structural({ axis: "row", index, remove: true }); }
  insertCol(index: number): void { this.structural({ axis: "col", index, remove: false }); }
  deleteCol(index: number): void { this.structural({ axis: "col", index, remove: true }); }

  private read(key: string): CellValue {
    if (!this.dirty.has(key)) return this.cache.get(key) ?? null;
    const backedge = this.stack.indexOf(key);
    if (backedge !== -1) {
      for (const member of this.stack.slice(backedge)) this.cycles.add(member);
      return Errors.CYCLE;
    }
    this.stack.push(key);
    const cell = this.cells.get(key);
    const dependencies = new Set<string>();
    let value: CellValue = cell?.input ?? null;
    if (cell?.expr) {
      this.counts.set(key, (this.counts.get(key) ?? 0) + 1);
      value = evaluateCell(cell.expr, dependency => {
        dependencies.add(dependency);
        return this.read(dependency);
      });
    }
    // A participating cycle cell cannot hide its own backedge with IFERROR.
    if (this.cycles.has(key)) value = Errors.CYCLE;
    this.graph.replace(key, dependencies);
    this.cache.set(key, value);
    this.stack.pop();
    this.dirty.delete(key);
    return value;
  }

  private recalculate(): void {
    this.cycles.clear();
    this.stack = [];
    for (const key of [...this.dirty]) {
      if (!this.cells.get(key)?.expr) this.read(key);
    }
    for (const key of [...this.dirty]) this.read(key);
  }

  private structural(edit: StructuralEdit): void {
    if (!Number.isSafeInteger(edit.index) || edit.index < 1) {
      throw new RangeError("Structural index must be a positive integer");
    }
    const next = new Map<string, Cell>();
    for (const [key, cell] of this.cells) {
      const moved = moveCell(key, edit);
      if (moved === null) continue;
      const input = typeof cell.input === "string" && cell.input.startsWith("=")
        ? rewriteFormula(cell.input, edit) : cell.input;
      next.set(moved, makeCell(input));
    }
    this.cells = next;
    this.graph.clear();
    this.cache.clear();
    this.counts.clear();
    this.dirty = new Set(next.keys());
    this.recalculate();
  }
}
''',
}
