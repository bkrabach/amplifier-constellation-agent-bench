import type { CellRef } from "./cell_ref.ts";
import { formatRef } from "./cell_ref.ts";
import type { CellValue } from "./errors.ts";
import { isError } from "./errors.ts";

/** Syntax nodes deliberately contain no evaluation or dependency state. */
export interface LiteralExpr {
  kind: "literal";
  value: CellValue;
}

export interface ReferenceExpr {
  kind: "ref";
  ref: CellRef;
}

export interface RangeExpr {
  kind: "range";
  start: CellRef;
  end: CellRef;
}

export interface UnaryExpr {
  kind: "unary";
  op: string;
  expr: Expr;
}

export interface BinaryExpr {
  kind: "binary";
  op: string;
  left: Expr;
  right: Expr;
}

export interface CallExpr {
  kind: "call";
  name: string;
  args: Expr[];
}

/** Discriminated unions remain erasable under Node's native TS execution. */
export type Expr =
  | LiteralExpr
  | ReferenceExpr
  | RangeExpr
  | UnaryExpr
  | BinaryExpr
  | CallExpr;

/** Structural editing needs one deterministic, parseable rendering. */
export function printExpr(expr: Expr): string {
  switch (expr.kind) {
    case "literal":
      if (typeof expr.value === "string" && !isError(expr.value)) {
        return `"${expr.value.replaceAll('"', '""')}"`;
      }
      return expr.value === null ? "0" : String(expr.value).toUpperCase();
    case "ref":
      return formatRef(expr.ref);
    case "range":
      return `${formatRef(expr.start)}:${formatRef(expr.end)}`;
    case "unary":
      return `(${expr.op}${printExpr(expr.expr)})`;
    case "binary":
      return `(${printExpr(expr.left)}${expr.op}${printExpr(expr.right)})`;
    case "call":
      return `${expr.name}(${expr.args.map(printExpr).join(",")})`;
  }
}