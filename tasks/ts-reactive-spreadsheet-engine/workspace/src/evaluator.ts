import type { Expr } from "./ast.ts";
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
    case "+":
      result = a + b;
      break;
    case "-":
      result = a - b;
      break;
    case "*":
      result = a * b;
      break;
    case "/":
      if (b === 0) return Errors.DIV0;
      result = a / b;
      break;
    case "^":
      result = a ** b;
      break;
    default:
      return Errors.VALUE;
  }
  return Number.isFinite(result) ? result : Errors.VALUE;
}

function aggregate(name: string, values: Value[]): CellValue {
  // Range arguments are already in row-major order; argument order is retained.
  const flattened: CellValue[] = values.flat();
  const error = flattened.find(isError);
  if (error !== undefined) {
    return error;
  }
  const numbers = flattened.filter((v): v is number => typeof v === "number");
  if (name === "COUNT") {
    return numbers.length;
  }
  if (name === "SUM") {
    return numbers.reduce((sum, n) => sum + n, 0);
  }
  if (numbers.length === 0) {
    return name === "AVG" ? Errors.DIV0 : 0;
  }
  if (name === "AVG") {
    return numbers.reduce((sum, n) => sum + n, 0) / numbers.length;
  }
  return name === "MIN" ? Math.min(...numbers) : Math.max(...numbers);
}

/** The read callback is also the authoritative dependency collector. */
export function evaluate(expr: Expr, read: Reader): Value {
  switch (expr.kind) {
    case "literal":
      return expr.value;
    case "ref":
      return read(address(expr.ref));
    case "range":
      return rangeAddresses(expr.start, expr.end).map(read);
    case "unary": {
      const n = numeric(scalar(evaluate(expr.expr, read)));
      return isError(n) ? n : expr.op === "-" ? -n : n;
    }
    case "binary":
      return binary(expr.op, scalar(evaluate(expr.left, read)), scalar(evaluate(expr.right, read)));
    case "call": {
      const args = expr.args;
      // Batch evaluation makes argument handling uniform for all functions.
      const values = args.map(arg => evaluate(arg, read));
      if (expr.name === "IF") {
        if (args.length !== 3) return Errors.VALUE;
        const condition = truth(scalar(values[0]));
        if (isError(condition)) return condition;
        return scalar(values[condition ? 1 : 2]);
      }
      if (expr.name === "IFERROR") {
        if (args.length !== 2) return Errors.VALUE;
        const first = scalar(values[0]);
        return isError(first) ? scalar(values[1]) : first;
      }
      if (["SUM", "AVG", "MIN", "MAX", "COUNT"].includes(expr.name)) {
        return aggregate(expr.name, values);
      }
      return Errors.NAME;
    }
  }
}

export function evaluateCell(expr: Expr, read: Reader): CellValue {
  return scalar(evaluate(expr, read));
}