import type { Expr } from "./ast.ts";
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
  if (typeof input !== "string" || !input.startsWith("=")) {
    return { input, expr: null };
  }
  try {
    return { input, expr: parseFormula(input) };
  } catch {
    return { input, expr: { kind: "literal", value: Errors.VALUE } };
  }
}

/**
 * Public edits are synchronous transactions: observers never see half-rewritten
 * formulas. Missing cells are implicit blanks, but still participate in edges.
 */
export class Sheet {
  private cells = new Map<string, Cell>();
  private cache = new Map<string, CellValue>();
  private graph = new DependencyGraph();
  private counts = new Map<string, number>();
  private dirty = new Set<string>();
  private visiting = new Set<string>();

  /** Capture invalidation using OLD edges before installing the new AST. */
  setCell(address: string, input: CellInput): void {
    const key = normalizeAddress(address);
    this.dirty = this.graph.affected(key);
    this.cells.set(key, makeCell(input));
    this.recalculate();
  }

  /** Reads are observational; evaluation is completed inside each edit. */
  getCell(address: string): CellValue {
    return this.cache.get(normalizeAddress(address)) ?? null;
  }

  /** Keep the user's original text until a structural edit needs a rewrite. */
  getFormula(address: string): string | null {
    const input = this.cells.get(normalizeAddress(address))?.input;
    return typeof input === "string" && input.startsWith("=") ? input : null;
  }

  /** Counts belong to addresses and include formula installation. */
  getEvalCount(address: string): number {
    return this.counts.get(normalizeAddress(address)) ?? 0;
  }

  resetEvalCounts(): void {
    this.counts.clear();
  }

  insertRow(index: number): void {
    this.structural({ axis: "row", index, remove: false });
  }

  deleteRow(index: number): void {
    this.structural({ axis: "row", index, remove: true });
  }

  insertCol(index: number): void {
    this.structural({ axis: "col", index, remove: false });
  }

  deleteCol(index: number): void {
    this.structural({ axis: "col", index, remove: true });
  }

  private read(key: string): CellValue {
    if (!this.dirty.has(key)) {
      return this.cache.get(key) ?? null;
    }
    if (this.visiting.has(key)) {
      return Errors.CYCLE;
    }
    // Existing cycle markers are retained until a full structural rebuild.
    if (this.cache.get(key) === Errors.CYCLE && this.cells.get(key)?.expr) {
      this.dirty.delete(key);
      return Errors.CYCLE;
    }
    this.visiting.add(key);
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
    this.graph.replace(key, dependencies);
    this.cache.set(key, value);
    this.visiting.delete(key);
    this.dirty.delete(key);
    return value;
  }

  private recalculate(): void {
    // Populate changed literals first, then calculate invalidated formulas.
    for (const key of [...this.dirty]) {
      if (!this.cells.get(key)?.expr) this.read(key);
    }
    for (const key of [...this.dirty]) {
      this.read(key);
    }
  }

  private structural(edit: StructuralEdit): void {
    if (!Number.isSafeInteger(edit.index) || edit.index < 1) {
      throw new RangeError("Structural index must be a positive integer");
    }
    // Build a separate cell map so formula locations and formula references
    // cannot disagree during the move. No intermediate map is observable.
    const next = new Map<string, Cell>();
    for (const [key, cell] of this.cells) {
      const moved = moveCell(key, edit);
      if (moved === null) {
        continue;
      }
      const input = typeof cell.input === "string" && cell.input.startsWith("=")
        ? rewriteFormula(cell.input, edit) : cell.input;
      next.set(moved, makeCell(input));
    }
    this.cells = next;
    this.graph.clear();
    this.cache.clear();
    this.counts.clear();
    this.dirty = new Set(next.keys());
    this.visiting.clear();
    this.recalculate();
  }
}