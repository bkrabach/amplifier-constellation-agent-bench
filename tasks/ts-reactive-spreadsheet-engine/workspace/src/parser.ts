import type { Expr } from "./ast.ts";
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

  peek(): Token {
    return this.tokens[this.at];
  }

  take(): Token {
    return this.tokens[this.at++];
  }

  accept(text: string): boolean {
    if (this.peek().text !== text) {
      return false;
    }
    this.at++;
    return true;
  }

  expect(text: string): void {
    if (!this.accept(text)) {
      throw new SyntaxError(`Expected ${text}`);
    }
  }

  comparison(): Expr {
    let left = this.additive();
    while (["=", "<>", "<", "<=", ">", ">="].includes(this.peek().text)) {
      left = {
        kind: "binary",
        op: this.take().text,
        left,
        right: this.additive(),
      };
    }
    return left;
  }

  additive(): Expr {
    let left = this.product();
    while (["+", "-"].includes(this.peek().text)) {
      left = {
        kind: "binary",
        op: this.take().text,
        left,
        right: this.product(),
      };
    }
    return left;
  }

  product(): Expr {
    let left = this.power();
    while (["*", "/"].includes(this.peek().text)) {
      left = {
        kind: "binary",
        op: this.take().text,
        left,
        right: this.power(),
      };
    }
    return left;
  }

  // Unary expressions are parsed first; exponent chains fold left.
  power(): Expr {
    let left = this.unary();
    while (this.accept("^")) {
      left = { kind: "binary", op: "^", left, right: this.unary() };
    }
    return left;
  }

  unary(): Expr {
    if (["+", "-"].includes(this.peek().text)) {
      return {
        kind: "unary",
        op: this.take().text,
        expr: this.unary(),
      };
    }
    return this.primary();
  }

  primary(): Expr {
    const token = this.take();
    if (token.kind === "number") {
      return { kind: "literal", value: Number(token.text) };
    }
    if (token.kind === "string" || token.kind === "error") {
      return { kind: "literal", value: token.text };
    }
    if (token.kind === "ref") {
      const start = parseRef(token.text);
      if (!this.accept(":")) {
        return { kind: "ref", ref: start };
      }
      const end = this.take();
      if (end.kind !== "ref") {
        throw new SyntaxError("Expected range end");
      }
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
      if (!this.accept("(")) {
        return { kind: "literal", value: Errors.NAME };
      }
      const args: Expr[] = [];
      if (!this.accept(")")) {
        do {
          args.push(this.comparison());
        } while (this.accept(","));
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