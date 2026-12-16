use crate::ast::{Expr, ExprKind as E, Literal, Stmt, StmtKind as S};
use crate::error::{compile_error, VmError};
use crate::lexer::{lex, Kind, Token};

pub fn parse(source: &str) -> Result<Vec<Stmt>, VmError> {
    let mut parser = Parser { tokens: lex(source)?, at: 0 };
    let mut statements = Vec::new();
    while parser.peek().kind != Kind::Eof { statements.push(parser.statement()?); }
    Ok(statements)
}
struct Parser { tokens: Vec<Token>, at: usize }
impl Parser {
    fn peek(&self) -> &Token { &self.tokens[self.at] }
    fn take(&mut self) -> Token {
        let token = self.peek().clone();
        if token.kind != Kind::Eof { self.at += 1; }
        token
    }
    fn check(&self, text: &str) -> bool {
        matches!(&self.peek().kind, Kind::Ident(s) | Kind::Symbol(s) if s == text)
    }
    fn eat(&mut self, text: &str) -> bool {
        if self.check(text) { self.take(); true } else { false }
    }
    fn expect(&mut self, text: &str) -> Result<(), VmError> {
        if self.eat(text) { Ok(()) } else { Err(compile_error(self.peek().line, format!("expected {text}"))) }
    }
    fn ident(&mut self) -> Result<String, VmError> {
        let token = self.take();
        match token.kind {
            Kind::Ident(s) => Ok(s),
            _ => Err(compile_error(token.line, "expected identifier")),
        }
    }
    fn block(&mut self) -> Result<Vec<Stmt>, VmError> {
        self.expect("{")?;
        let mut body = Vec::new();
        while !self.check("}") && self.peek().kind != Kind::Eof { body.push(self.statement()?); }
        self.expect("}")?;
        Ok(body)
    }
    fn statement(&mut self) -> Result<Stmt, VmError> {
        let line = self.peek().line;
        let kind = if self.eat("let") {
            let name = self.ident()?;
            self.expect("=")?;
            let value = self.expression(0)?;
            self.expect(";")?;
            S::Let(name, value)
        } else if self.eat("fn") {
            let name = self.ident()?;
            self.expect("(")?;
            let mut params = Vec::new();
            if !self.check(")") {
                loop {
                    params.push(self.ident()?);
                    if !self.eat(",") { break; }
                }
            }
            self.expect(")")?;
            S::Function(name, params, self.block()?)
        } else if self.eat("if") {
            let cond = self.expression(0)?;
            let yes = self.block()?;
            let no = if self.eat("else") { self.block()? } else { Vec::new() };
            S::If(cond, yes, no)
        } else if self.eat("while") {
            let cond = self.expression(0)?;
            S::While(cond, self.block()?)
        } else if self.eat("return") {
            let expr = self.expression(0)?;
            self.expect(";")?;
            S::Return(expr)
        } else if self.check("{") {
            S::Block(self.block()?)
        } else {
            let expr = self.expression(0)?;
            self.expect(";")?;
            S::Expr(expr)
        };
        Ok(Stmt { kind, line })
    }
    fn expression(&mut self, minimum: u8) -> Result<Expr, VmError> {
        let token = self.take();
        let line = token.line;
        let kind = match token.kind {
            Kind::Int(n) => E::Literal(Literal::Int(n)),
            Kind::Str(s) => E::Literal(Literal::Str(s)),
            Kind::Ident(s) => match s.as_str() {
                "true" => E::Literal(Literal::Bool(true)), "false" => E::Literal(Literal::Bool(false)),
                "nil" => E::Literal(Literal::Nil), _ => E::Var(s),
            },
            Kind::Symbol(s) if s == "-" || s == "!" => E::Unary(s, Box::new(self.expression(7)?)),
            Kind::Symbol(s) if s == "(" => {
                let result = self.expression(0)?;
                self.expect(")")?;
                result.kind
            }
            Kind::Symbol(s) if s == "[" => E::List(self.arguments("]")?),
            _ => return Err(compile_error(line, "expected expression")),
        };
        let mut left = Expr { kind, line };
        loop {
            if minimum <= 8 && self.eat("(") {
                let args = self.arguments(")")?;
                left = Expr { kind: E::Call(Box::new(left), args), line };
                continue;
            }
            if minimum <= 8 && self.eat("[") {
                let index = self.expression(0)?;
                self.expect("]")?;
                left = Expr { kind: E::Index(Box::new(left), Box::new(index)), line };
                continue;
            }
            let op = match &self.peek().kind { Kind::Symbol(s) => s.clone(), _ => break };
            let precedence = match op.as_str() {
                "=" => 1, "==" | "!=" => 2, "<" | "<=" | ">" | ">=" => 3,
                "+" | "-" => 4, "*" | "/" | "%" => 5, _ => break,
            };
            if precedence < minimum { break; }
            self.take();
            let right = self.expression(if op == "=" { precedence } else { precedence + 1 })?;
            left = if op == "=" {
                if let E::Var(name) = left.kind {
                    Expr { kind: E::Assign(name, Box::new(right)), line }
                } else { return Err(compile_error(line, "invalid assignment target")); }
            } else { Expr { kind: E::Binary(Box::new(left), op, Box::new(right)), line } };
        }
        Ok(left)
    }
    fn arguments(&mut self, end: &str) -> Result<Vec<Expr>, VmError> {
        let mut args = Vec::new();
        if !self.check(end) {
            loop {
                args.push(self.expression(0)?);
                if !self.eat(",") { break; }
            }
        }
        self.expect(end)?;
        Ok(args)
    }
}
