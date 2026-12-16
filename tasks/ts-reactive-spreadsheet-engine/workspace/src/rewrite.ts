import type { Expr } from "./ast.ts";
import { printExpr } from "./ast.ts";
import type { CellRef, StructuralEdit } from "./cell_ref.ts";
import { Errors } from "./errors.ts";
import { parseFormula } from "./parser.ts";

function shifted(ref: CellRef, edit: StructuralEdit): CellRef | null {
  const out = { ...ref };
  const n = out[edit.axis];
  if (edit.remove && n === edit.index) return null;
  if (n >= edit.index) out[edit.axis] += edit.remove ? -1 : 1;
  return out;
}

function rewrite(expr: Expr, edit: StructuralEdit): Expr {
  switch (expr.kind) {
    case "literal": return expr;
    case "ref": {
      const ref = shifted(expr.ref, edit);
      return ref ? { kind: "ref", ref } : { kind: "literal", value: Errors.REF };
    }
    case "range": {
      const start = shifted(expr.start, edit);
      const end = shifted(expr.end, edit);
      if (!start || !end) return { kind: "literal", value: Errors.REF };
      return { kind: "range", start, end };
    }
    case "unary": return { ...expr, expr: rewrite(expr.expr, edit) };
    case "binary":
      return { ...expr, left: rewrite(expr.left, edit), right: rewrite(expr.right, edit) };
    case "call": return { ...expr, args: expr.args.map(arg => rewrite(arg, edit)) };
  }
}

/** Parse then print so strings and error literals cannot be mistaken for refs. */
export function rewriteFormula(formula: string, edit: StructuralEdit): string {
  try {
    return `=${printExpr(rewrite(parseFormula(formula), edit))}`;
  } catch {
    // Malformed formula text stays malformed, rather than aborting a sheet edit.
    return formula;
  }
}