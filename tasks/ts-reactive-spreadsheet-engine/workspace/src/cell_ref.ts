/** A parsed address retains anchors independently for each axis. */
export interface CellRef {
  col: number;
  row: number;
  absCol: boolean;
  absRow: boolean;
}

export function columnNumber(label: string): number {
  let n = 0;
  for (const c of label.toUpperCase()) {
    if (c < "A" || c > "Z") {
      throw new RangeError("Invalid column");
    }
    n = n * 26 + c.charCodeAt(0) - 64;
  }
  if (!Number.isSafeInteger(n) || n < 1) {
    throw new RangeError("Invalid column");
  }
  return n;
}

export function columnLabel(col: number): string {
  if (!Number.isSafeInteger(col) || col < 1) {
    throw new RangeError("Invalid column");
  }
  let out = "";
  for (let n = col; n > 0; n = Math.floor((n - 1) / 26)) {
    out = String.fromCharCode(65 + (n - 1) % 26) + out;
  }
  return out;
}

export function parseRef(text: string): CellRef {
  const m = /^(\$?)([A-Za-z]+)(\$?)([1-9]\d*)$/.exec(text);
  if (!m) {
    throw new RangeError("Invalid cell address");
  }
  const row = Number(m[4]);
  if (!Number.isSafeInteger(row)) {
    throw new RangeError("Invalid row");
  }
  return {
    col: columnNumber(m[2]),
    row,
    absCol: m[1] === "$",
    absRow: m[3] === "$",
  };
}

export function formatRef(ref: CellRef): string {
  return `${ref.absCol ? "$" : ""}${columnLabel(ref.col)}${ref.absRow ? "$" : ""}${ref.row}`;
}

export function address(ref: CellRef): string {
  return `${columnLabel(ref.col)}${ref.row}`;
}

/** External addresses are case-insensitive but must not contain anchors. */
export function normalizeAddress(text: string): string {
  const ref = parseRef(text);
  if (ref.absCol || ref.absRow) {
    throw new RangeError("Anchors are formula-only");
  }
  return address(ref);
}

export type Axis = "row" | "col";
export interface StructuralEdit {
  axis: Axis;
  index: number;
  remove: boolean;
}

/** Stored cell positions always move, independently of formula anchors. */
export function moveCell(key: string, edit: StructuralEdit): string | null {
  const ref = parseRef(key);
  const n = ref[edit.axis];
  if (edit.remove && n === edit.index) {
    return null;
  }
  if (n >= edit.index) {
    ref[edit.axis] += edit.remove ? -1 : 1;
  }
  return address(ref);
}