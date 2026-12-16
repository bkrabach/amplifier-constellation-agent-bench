//! Stack machine execution and ownership boundaries.
//!
//! A frame's base is the index of its first argument, immediately following
//! the callee value. Local slots are relative to base; open cells use absolute
//! stack indices. Script locals start at zero without a preceding callee.
//! All language objects are addressed through the nonmoving arena.
use std::collections::HashMap;
use std::rc::Rc;
use crate::error::{StackFrame, VmError};
use crate::heap::{GcStats, Heap, ObjId, Object, Upvalue, Value};
use crate::opcode::{Capture, Function, Op};
use crate::{compiler, parser};

#[derive(Clone, Copy, Debug)]
pub struct VmConfig { pub stress_gc: bool, pub next_gc: usize }
impl Default for VmConfig {
    fn default() -> Self { Self { stress_gc: false, next_gc: 1024 } }
}
struct Frame { closure: ObjId, function: Rc<Function>, ip: usize, base: usize }
pub struct Vm {
    heap: Heap, config: VmConfig, next_gc: usize,
    stack: Vec<Value>, frames: Vec<Frame>, open: Vec<ObjId>,
    globals: HashMap<String, Value>, output: Vec<String>, last_result: Value,
}
impl Vm {
    pub fn new(config: VmConfig) -> Self {
        Self { heap: Heap::new(), config, next_gc: config.next_gc.max(1),
            stack: Vec::new(), frames: Vec::new(), open: Vec::new(),
            globals: HashMap::new(), output: Vec::new(), last_result: Value::Nil }
    }
    pub fn output(&self) -> &[String] { &self.output }
    pub fn get_global(&self, name: &str) -> Option<Value> { self.globals.get(name).copied() }
    pub fn gc_stats(&self) -> GcStats { self.heap.stats }
    fn roots(&self) -> Vec<Value> {
        let mut roots: Vec<Value> = self.globals.values().copied().collect();
        roots.push(self.last_result);
        roots
    }
    pub fn collect_garbage(&mut self) -> GcStats {
        self.heap.collect(&self.roots());
        self.next_gc = (self.heap.stats.live_objects * 2).max(self.config.next_gc).max(1);
        self.heap.stats
    }
    fn allocate(&mut self, object: Object) -> ObjId {
        if self.config.stress_gc || self.heap.stats.live_objects >= self.next_gc {
            let roots = self.roots();
            self.heap.collect(&roots);
            self.next_gc = (self.heap.stats.live_objects * 2).max(self.config.next_gc).max(1);
        }
        self.heap.allocate(object)
    }
    pub fn run(&mut self, source: &str) -> Result<Value, VmError> {
        let function = compiler::compile(&parser::parse(source)?)?;
        self.output.clear();
        self.last_result = Value::Nil;
        let closure = self.allocate(Object::Closure { function: function.clone(), upvalues: Vec::new() });
        self.frames.push(Frame { closure, function, ip: 0, base: 0 });
        let result = self.execute();
        let result = match result {
            Ok(value) => { self.last_result = value; Ok(value) }
            Err(message) => Err(self.runtime_error(message)),
        };
        self.close_from(0);
        self.frames.clear();
        self.stack.clear();
        result
    }
    fn runtime_error(&self, message: String) -> VmError {
        let trace = self.frames.iter().rev().take(1).map(|frame| StackFrame {
            function: frame.function.name.clone(),
            line: frame.function.code[frame.ip.saturating_sub(1)].line,
        }).collect();
        VmError::Runtime { message, trace }
    }
    fn pop(&mut self) -> Value { self.stack.pop().expect("verified bytecode stack") }
    fn capture(&mut self, slot: usize) -> ObjId {
        let id = self.allocate(Object::Upvalue(Upvalue::Open(slot)));
        self.open.push(id);
        id
    }
    fn close_from(&mut self, from: usize) {
        let mut remaining = Vec::new();
        for id in self.open.drain(..) {
            let slot = match self.heap.get(id) { Object::Upvalue(Upvalue::Open(slot)) => *slot, _ => continue };
            if slot >= from {
                *self.heap.get_mut(id) = Object::Upvalue(Upvalue::Closed(self.stack[slot]));
            } else { remaining.push(id); }
        }
        self.open = remaining;
    }
    fn upvalue(&self, index: usize) -> ObjId {
        match self.heap.get(self.frames.last().unwrap().closure) {
            Object::Closure { upvalues, .. } => upvalues[index], _ => unreachable!(),
        }
    }
    fn read_upvalue(&self, id: ObjId) -> Value {
        match self.heap.get(id) {
            Object::Upvalue(Upvalue::Open(slot)) => self.stack[*slot],
            Object::Upvalue(Upvalue::Closed(value)) => *value, _ => unreachable!(),
        }
    }
    fn truth(value: Value) -> bool { !matches!(value, Value::Nil | Value::Bool(false)) }
    fn execute(&mut self) -> Result<Value, String> {
        loop {
            let frame = self.frames.last_mut().unwrap();
            let instruction = frame.function.code[frame.ip].clone();
            frame.ip += 1;
            let base = frame.base;
            match instruction.op {
                Op::Constant(value) => self.stack.push(value),
                Op::String(text) => { let id = self.allocate(Object::String(text)); self.stack.push(Value::Obj(id)); }
                Op::List(count) => {
                    let values = self.stack.split_off(self.stack.len() - count);
                    let id = self.allocate(Object::List(values));
                    self.stack.push(Value::Obj(id));
                }
                Op::GetLocal(slot) => self.stack.push(self.stack[base + slot]),
                Op::SetLocal(slot) => self.stack[base + slot] = *self.stack.last().unwrap(),
                Op::GetGlobal(name) => {
                    let value = self.globals.get(&name).copied().ok_or_else(|| format!("undefined variable: {name}"))?;
                    self.stack.push(value);
                }
                Op::DefineGlobal(name) => { let value = self.pop(); self.globals.insert(name, value); }
                Op::SetGlobal(name) => {
                    if !self.globals.contains_key(&name) { return Err(format!("undefined variable: {name}")); }
                    self.globals.insert(name, *self.stack.last().unwrap());
                }
                Op::GetUpvalue(index) => { let value = self.read_upvalue(self.upvalue(index)); self.stack.push(value); }
                Op::SetUpvalue(index) => {
                    let value = *self.stack.last().unwrap();
                    let id = self.upvalue(index);
                    match self.heap.get_mut(id) {
                        Object::Upvalue(Upvalue::Open(slot)) => self.stack[*slot] = value,
                        Object::Upvalue(Upvalue::Closed(old)) => *old = value, _ => unreachable!(),
                    }
                }
                Op::CloseUpvalue => { self.close_from(self.stack.len() - 1); self.pop(); }
                Op::Pop => { self.pop(); }
                Op::Jump(target) => self.frames.last_mut().unwrap().ip = target,
                Op::JumpIfFalse(target) => {
                    if !Self::truth(self.pop()) { self.frames.last_mut().unwrap().ip = target; }
                }
                Op::Closure(function, captures) => {
                    let mut upvalues = Vec::new();
                    for capture in captures {
                        upvalues.push(match capture {
                            Capture::Local(slot) => self.capture(base + slot),
                            Capture::Upvalue(index) => self.upvalue(index),
                        });
                    }
                    let id = self.allocate(Object::Closure { function, upvalues });
                    self.stack.push(Value::Obj(id));
                }
                Op::Call(arity) => {
                    let callee = self.stack.len() - arity - 1;
                    let (closure, function) = match self.stack[callee] {
                        Value::Obj(id) => match self.heap.get(id) {
                            Object::Closure { function, .. } => (id, function.clone()),
                            _ => return Err("not callable".into()),
                        },
                        _ => return Err("not callable".into()),
                    };
                    if arity != function.arity {
                        return Err(format!("arity mismatch: expected {}, got {arity}", function.arity));
                    }
                    if self.frames.len() >= 256 { return Err("call stack limit".into()); }
                    self.frames.push(Frame { closure, function, ip: 0, base: callee + 1 });
                }
                Op::Return => {
                    let result = self.pop();
                    self.close_from(base + 1);
                    self.frames.pop();
                    self.stack.truncate(base.saturating_sub(1));
                    if self.frames.is_empty() { return Ok(result); }
                    self.stack.push(result);
                }
                Op::Unary(op) => {
                    let value = self.pop();
                    let result = match (op.as_str(), value) {
                        ("!", value) => Value::Bool(!Self::truth(value)),
                        ("-", Value::Int(n)) => Value::Int(n.checked_neg().ok_or("integer overflow")?),
                        _ => return Err("invalid unary operand".into()),
                    };
                    self.stack.push(result);
                }
                Op::Binary(op) => {
                    let right = self.pop(); let left = self.pop();
                    let result = self.binary(left, &op, right)?;
                    self.stack.push(result);
                }
                Op::Print => {
                    let value = self.pop(); self.output.push(self.format_value(&value)); self.stack.push(Value::Nil);
                }
                Op::Len => {
                    let value = self.pop();
                    let size = match value {
                        Value::Obj(id) => match self.heap.get(id) {
                            Object::List(values) => values.len(), Object::String(s) => s.chars().count(),
                            _ => return Err("len expects list or string".into()),
                        }, _ => return Err("len expects list or string".into()),
                    };
                    self.stack.push(Value::Int(size as i64));
                }
                Op::Push => {
                    let value = self.pop(); let list = self.pop();
                    match list {
                        Value::Obj(id) => match self.heap.get_mut(id) {
                            Object::List(values) => values.push(value), _ => return Err("push expects list".into()),
                        }, _ => return Err("push expects list".into()),
                    }
                    self.stack.push(Value::Nil);
                }
                Op::Index => {
                    let index = self.pop(); let list = self.pop();
                    let value = match (list, index) {
                        (Value::Obj(id), Value::Int(n)) => match self.heap.get(id) {
                            Object::List(values) => usize::try_from(n).ok().and_then(|i| values.get(i)).copied().ok_or("index out of bounds")?,
                            _ => return Err("index expects list and integer".into()),
                        }, _ => return Err("index expects list and integer".into()),
                    };
                    self.stack.push(value);
                }
            }
        }
    }
    fn binary(&mut self, left: Value, op: &str, right: Value) -> Result<Value, String> {
        if op == "==" || op == "!=" {
            let equal = match (left, right) {
                (Value::Obj(a), Value::Obj(b)) => match (self.heap.get(a), self.heap.get(b)) {
                    (Object::String(a), Object::String(b)) => a == b, _ => a == b,
                }, _ => left == right,
            };
            return Ok(Value::Bool(if op == "==" { equal } else { !equal }));
        }
        if op == "+" {
            if let (Value::Obj(a), Value::Obj(b)) = (left, right) {
                if let (Object::String(a), Object::String(b)) = (self.heap.get(a), self.heap.get(b)) {
                    let text = format!("{a}{b}");
                    return Ok(Value::Obj(self.allocate(Object::String(text))));
                }
            }
        }
        let (a, b) = match (left, right) {
            (Value::Int(a), Value::Int(b)) => (a, b), _ => return Err("invalid binary operands".into()),
        };
        if (op == "/" || op == "%") && b == 0 { return Err("division by zero".into()); }
        let number = match op {
            "+" => a.checked_add(b), "-" => a.checked_sub(b), "*" => a.checked_mul(b),
            "/" => a.checked_div(b), "%" => a.checked_rem(b),
            "<" => return Ok(Value::Bool(a < b)), "<=" => return Ok(Value::Bool(a <= b)),
            ">" => return Ok(Value::Bool(a > b)), ">=" => return Ok(Value::Bool(a >= b)),
            _ => return Err("unknown operator".into()),
        };
        Ok(Value::Int(number.ok_or("integer overflow")?))
    }
    pub fn format_value(&self, value: &Value) -> String { self.render(*value, &mut Vec::new()) }
    fn render(&self, value: Value, seen: &mut Vec<ObjId>) -> String {
        match value {
            Value::Int(n) => n.to_string(), Value::Bool(b) => b.to_string(), Value::Nil => "nil".into(),
            Value::Obj(id) => match self.heap.get(id) {
                Object::String(s) => s.clone(),
                Object::Closure { function, .. } => format!("<fn {}>", function.name),
                Object::Upvalue(_) => "<upvalue>".into(),
                Object::List(values) => {
                    if seen.contains(&id) { return "<cycle>".into(); }
                    seen.push(id);
                    let items: Vec<String> = values.iter().map(|v| self.render(*v, seen)).collect();
                    seen.pop(); format!("[{}]", items.join(", "))
                }
            },
        }
    }
}
