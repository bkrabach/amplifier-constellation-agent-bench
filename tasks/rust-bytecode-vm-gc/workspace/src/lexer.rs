use crate::error::{compile_error, VmError};

#[derive(Clone, Debug, PartialEq)]
pub enum Kind { Int(i64), Str(String), Ident(String), Symbol(String), Eof }
#[derive(Clone, Debug)]
pub struct Token { pub kind: Kind, pub line: usize }

pub fn lex(source: &str) -> Result<Vec<Token>, VmError> {
    let chars: Vec<char> = source.chars().collect();
    let (mut i, mut line) = (0, 1);
    let mut tokens = Vec::new();
    while i < chars.len() {
        let c = chars[i];
        if c.is_whitespace() {
            if c == '\n' { line += 1; }
            i += 1;
            continue;
        }
        if c == '/' && chars.get(i + 1) == Some(&'/') {
            while i < chars.len() && chars[i] != '\n' { i += 1; }
            continue;
        }
        let start_line = line;
        let kind = if c.is_ascii_digit() {
            let start = i;
            while i < chars.len() && chars[i].is_ascii_digit() { i += 1; }
            let text: String = chars[start..i].iter().collect();
            Kind::Int(text.parse().map_err(|_| compile_error(line, "integer out of range"))?)
        } else if c.is_ascii_alphabetic() || c == '_' {
            let start = i;
            while i < chars.len() && (chars[i].is_ascii_alphanumeric() || chars[i] == '_') { i += 1; }
            Kind::Ident(chars[start..i].iter().collect())
        } else if c == '"' {
            i += 1;
            let mut value = String::new();
            while i < chars.len() && chars[i] != '"' {
                let mut ch = chars[i];
                if ch == '\\' {
                    i += 1;
                    ch = match chars.get(i) {
                        Some('n') => '\n', Some('t') => '\t', Some('"') => '"', Some('\\') => '\\',
                        _ => return Err(compile_error(line, "invalid string escape")),
                    };
                } else if ch == '\n' { line += 1; }
                value.push(ch);
                i += 1;
            }
            if i == chars.len() { return Err(compile_error(start_line, "unterminated string")); }
            i += 1;
            Kind::Str(value)
        } else {
            i += 1;
            let mut symbol = c.to_string();
            if matches!(c, '=' | '!' | '<' | '>') && chars.get(i) == Some(&'=') {
                symbol.push('=');
                i += 1;
            } else if !"+-*/%!=<>;(),{}[]".contains(c) {
                return Err(compile_error(line, format!("unexpected character {c}")));
            }
            Kind::Symbol(symbol)
        };
        tokens.push(Token { kind, line: start_line });
    }
    tokens.push(Token { kind: Kind::Eof, line });
    Ok(tokens)
}
