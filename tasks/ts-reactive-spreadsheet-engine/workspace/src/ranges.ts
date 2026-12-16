import type { CellRef } from "./cell_ref.ts";
import { address } from "./cell_ref.ts";

interface Rectangle {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

/**
 * Orientation matters when rewriting endpoints, but not when reading a range.
 * Anchors control rewriting only, never the rectangle's current contents.
 */
function rectangle(start: CellRef, end: CellRef): Rectangle {
  return {
    left: Math.min(start.col, end.col),
    right: Math.max(start.col, end.col),
    top: Math.min(start.row, end.row),
    bottom: Math.max(start.row, end.row),
  };
}

/** Inclusive rectangles, in row-major order, allow reversed endpoints. */
export function rangeAddresses(start: CellRef, end: CellRef): string[] {
  const out: string[] = [];
  const { left, right, top, bottom } = rectangle(start, end);
  for (let row = top; row <= bottom; row++) {
    for (let col = left; col <= right; col++) {
      out.push(address({ row, col, absCol: false, absRow: false }));
    }
  }
  return out;
}
