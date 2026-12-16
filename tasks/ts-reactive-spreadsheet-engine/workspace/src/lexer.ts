export interface Token {
  kind: "number" | "string" | "ref" | "name" | "error" | "symbol" | "end";
  text: string;
}

/** Small offline lexer: no eval(), generated code, or runtime dependencies. */
export function tokenize(source: string): Token[] {
  const tokens: Token[] = [];
  let at = 0;
  while (at < source.length) {
    const rest = source.slice(at);
    const whitespace = /^\s+/.exec(rest);
    if (whitespace) {
      at += whitespace[0].length;
      continue;
    }
    if (rest[0] === '"') {
      let text = "";
      let closed = false;
      at++;
      while (at < source.length) {
        const char = source[at++];
        if (char !== '"') {
          text += char;
        } else if (source[at] === '"') {
          text += '"';
          at++;
        } else {
          closed = true;
          break;
        }
      }
      if (!closed) throw new SyntaxError("Unterminated string");
      tokens.push({ kind: "string", text });
      continue;
    }
    const error = /^#(?:DIV\/0!|REF!|CYCLE!|VALUE!|NAME\?)/i.exec(rest);
    if (error) {
      tokens.push({ kind: "error", text: error[0].toUpperCase() });
      at += error[0].length;
      continue;
    }
    const number = /^(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?/.exec(rest);
    if (number) {
      tokens.push({ kind: "number", text: number[0] });
      at += number[0].length;
      continue;
    }
    const ref = /^\$?[A-Za-z]+\$?[1-9]\d*(?![A-Za-z0-9_])/.exec(rest);
    if (ref) {
      tokens.push({ kind: "ref", text: ref[0].toUpperCase() });
      at += ref[0].length;
      continue;
    }
    const name = /^[A-Za-z_][A-Za-z_0-9]*/.exec(rest);
    if (name) {
      tokens.push({ kind: "name", text: name[0].toUpperCase() });
      at += name[0].length;
      continue;
    }
    const op = /^(?:<=|>=|<>|[+\-*/^=<>():,])/.exec(rest);
    if (!op) throw new SyntaxError(`Unexpected character at ${at}`);
    tokens.push({ kind: "symbol", text: op[0] });
    at += op[0].length;
  }
  tokens.push({ kind: "end", text: "" });
  return tokens;
}