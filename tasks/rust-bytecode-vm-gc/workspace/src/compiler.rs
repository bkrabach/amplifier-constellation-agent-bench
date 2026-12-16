//! Lower lexical names into stack-slot and upvalue instructions.
//!
//! Each compiler context describes one function. A nested context records
//! capture descriptors which are materialized into cells when Closure runs.
//! Bytecode keeps a source line on every instruction for runtime diagnostics.
use std::rc::Rc;
use crate::ast::{Expr, ExprKind as E, Literal, Stmt, StmtKind as S};
use crate::error::{compile_error, VmError};
use crate::heap::Value;
use crate::opcode::{Capture, Function, Instruction, Op};

struct Local { name: String, depth: usize, captured: bool }
struct Context { function: Function, locals: Vec<Local>, captures: Vec<Capture>, depth: usize }
struct Compiler { contexts: Vec<Context> }
enum Place { Local(usize), Upvalue(usize), Global(String) }

pub fn compile(statements: &[Stmt]) -> Result<Rc<Function>, VmError> {
    let context = Context {
        function: Function { name: "<script>".into(), arity: 0, code: Vec::new() },
        locals: Vec::new(), captures: Vec::new(), depth: 0,
    };
    let mut compiler = Compiler { contexts: vec![context] };
    for stmt in statements { compiler.statement(stmt)?; }
    compiler.emit(Op::Constant(Value::Nil), 1);
    compiler.emit(Op::Return, 1);
    Ok(Rc::new(compiler.contexts.pop().unwrap().function))
}
impl Compiler {
    fn current(&mut self) -> &mut Context { self.contexts.last_mut().unwrap() }
    fn emit(&mut self, op: Op, line: usize) -> usize {
        let code = &mut self.current().function.code;
        code.push(Instruction { op, line });
        code.len() - 1
    }
    fn offset(&mut self) -> usize { self.current().function.code.len() }
    fn patch(&mut self, at: usize) {
        let end = self.offset();
        match &mut self.current().function.code[at].op {
            Op::Jump(target) | Op::JumpIfFalse(target) => *target = end,
            _ => unreachable!(),
        }
    }
    fn capture(&mut self, context: usize, capture: Capture) -> usize {
        let captures = &mut self.contexts[context].captures;
        if let Some(at) = captures.iter().position(|item| *item == capture) { return at; }
        captures.push(capture);
        captures.len() - 1
    }
    fn resolve(&mut self, context: usize, name: &str) -> Place {
        if let Some(index) = self.contexts[context].locals.iter().rposition(|local| local.name == name) {
            return Place::Local(index);
        }
        if context == 0 { return Place::Global(name.into()); }
        match self.resolve(context - 1, name) {
            Place::Local(slot) => {
                self.contexts[context - 1].locals[slot].captured = true;
                Place::Upvalue(self.capture(context, Capture::Local(slot)))
            }
            Place::Upvalue(slot) => Place::Upvalue(self.capture(context, Capture::Upvalue(slot + 1))),
            global => global,
        }
    }
    fn place(&mut self, name: &str, store: bool, line: usize) {
        let place = self.resolve(self.contexts.len() - 1, name);
        let op = match (place, store) {
            (Place::Local(n), false) => Op::GetLocal(n), (Place::Local(n), true) => Op::SetLocal(n),
            (Place::Upvalue(n), false) => Op::GetUpvalue(n), (Place::Upvalue(n), true) => Op::SetUpvalue(n),
            (Place::Global(n), false) => Op::GetGlobal(n), (Place::Global(n), true) => Op::SetGlobal(n),
        };
        self.emit(op, line);
    }
    fn bind(&mut self, name: &str, line: usize) -> Result<(), VmError> {
        let ctx = self.current();
        if ctx.depth == 0 { self.emit(Op::DefineGlobal(name.into()), line); }
        else {
            if ctx.locals.iter().rev().take_while(|l| l.depth == ctx.depth).any(|l| l.name == name) {
                return Err(compile_error(line, "duplicate local binding"));
            }
            ctx.locals.push(Local { name: name.into(), depth: ctx.depth, captured: false });
        }
        Ok(())
    }
    fn block(&mut self, statements: &[Stmt], line: usize) -> Result<(), VmError> {
        self.current().depth += 1;
        for stmt in statements { self.statement(stmt)?; }
        let depth = self.current().depth;
        while self.current().locals.last().is_some_and(|local| local.depth == depth) {
            let local = self.current().locals.pop().unwrap();
            self.emit(if local.captured && local.depth > depth { Op::CloseUpvalue } else { Op::Pop }, line);
        }
        self.current().depth -= 1;
        Ok(())
    }
    fn statement(&mut self, stmt: &Stmt) -> Result<(), VmError> {
        let line = stmt.line;
        match &stmt.kind {
            S::Let(name, value) => { self.expression(value)?; self.bind(name, line)?; }
            S::Expr(expr) => { self.expression(expr)?; self.emit(Op::Pop, line); }
            S::Return(expr) => { self.expression(expr)?; self.emit(Op::Return, line); }
            S::Block(body) => self.block(body, line)?,
            S::If(cond, yes, no) => {
                self.expression(cond)?;
                let otherwise = self.emit(Op::JumpIfFalse(0), line);
                self.block(yes, line)?;
                let end = self.emit(Op::Jump(0), line);
                self.patch(otherwise);
                self.block(no, line)?;
                self.patch(end);
            }
            S::While(cond, body) => {
                let start = self.offset();
                self.expression(cond)?;
                let end = self.emit(Op::JumpIfFalse(0), line);
                self.block(body, line)?;
                self.emit(Op::Jump(start), line);
                self.patch(end);
            }
            S::Function(name, params, body) => {
                // Reserve the local slot before compiling: local recursion captures itself.
                let local = self.current().depth > 0;
                if local { self.emit(Op::Constant(Value::Nil), line); self.bind(name, line)?; }
                self.contexts.push(Context {
                    function: Function { name: name.clone(), arity: params.len(), code: Vec::new() },
                    locals: Vec::new(), captures: Vec::new(), depth: 1,
                });
                for param in params { self.bind(param, line)?; }
                for stmt in body { self.statement(stmt)?; }
                self.emit(Op::Constant(Value::Nil), line);
                self.emit(Op::Return, line);
                let nested = self.contexts.pop().unwrap();
                self.emit(Op::Closure(Rc::new(nested.function), nested.captures), line);
                if local { self.place(name, true, line); self.emit(Op::Pop, line); }
                else { self.bind(name, line)?; }
            }
        }
        Ok(())
    }
    fn expression(&mut self, expr: &Expr) -> Result<(), VmError> {
        let line = expr.line;
        match &expr.kind {
            E::Literal(literal) => {
                let op = match literal {
                    Literal::Int(n) => Op::Constant(Value::Int(*n)),
                    Literal::Bool(b) => Op::Constant(Value::Bool(*b)),
                    Literal::Nil => Op::Constant(Value::Nil), Literal::Str(s) => Op::String(s.clone()),
                };
                self.emit(op, line);
            }
            E::Var(name) => self.place(name, false, line),
            E::Assign(name, value) => { self.expression(value)?; self.place(name, true, line); }
            E::Unary(op, right) => { self.expression(right)?; self.emit(Op::Unary(op.clone()), line); }
            E::Binary(left, op, right) => {
                self.expression(left)?; self.expression(right)?; self.emit(Op::Binary(op.clone()), line);
            }
            E::List(items) => {
                for item in items { self.expression(item)?; }
                self.emit(Op::List(items.len()), line);
            }
            E::Index(list, index) => {
                self.expression(list)?; self.expression(index)?; self.emit(Op::Index, line);
            }
            E::Call(callee, args) => {
                let builtin = if let E::Var(name) = &callee.kind {
                    match name.as_str() {
                        "print" => Some((Op::Print, 1)), "len" => Some((Op::Len, 1)),
                        "push" => Some((Op::Push, 2)), _ => None,
                    }
                } else { None };
                if let Some((op, arity)) = builtin {
                    if args.len() != arity { return Err(compile_error(line, "builtin arity mismatch")); }
                    for arg in args { self.expression(arg)?; }
                    self.emit(op, line);
                } else {
                    self.expression(callee)?;
                    for arg in args { self.expression(arg)?; }
                    self.emit(Op::Call(args.len()), line);
                }
            }
        }
        Ok(())
    }
}
