/** Spreadsheet failures are values, not thrown JavaScript exceptions. */
export const Errors = {
  DIV0: "#DIV/0!",
  REF: "#REF!",
  CYCLE: "#CYCLE!",
  VALUE: "#VALUE!",
  NAME: "#NAME?",
} as const;

export type ErrorCode = typeof Errors[keyof typeof Errors];
export type CellValue = number | boolean | string | null;
export type CellInput = number | string | null;

const codes = new Set<string>(Object.values(Errors));

export function isError(value: CellValue): value is ErrorCode {
  return typeof value === "string" && codes.has(value);
}

/** Arithmetic accepts blanks and booleans, but never silently parses text. */
export function numeric(value: CellValue): number | ErrorCode {
  if (isError(value)) return value;
  if (value === null) return 0;
  if (typeof value === "number") return value;
  if (typeof value === "boolean") return value ? 1 : 0;
  return Errors.VALUE;
}

export function truth(value: CellValue): boolean | ErrorCode {
  if (isError(value)) return value;
  if (value === null) return false;
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return value !== 0;
  return Errors.VALUE;
}