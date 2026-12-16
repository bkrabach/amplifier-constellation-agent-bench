use std::rc::Rc;
use crate::heap::Value;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Capture { Local(usize), Upvalue(usize) }
#[derive(Clone, Debug)]
pub enum Op {
    Constant(Value), String(String), List(usize),
    GetLocal(usize), SetLocal(usize),
    GetUpvalue(usize), SetUpvalue(usize),
    GetGlobal(String), DefineGlobal(String), SetGlobal(String),
    CloseUpvalue, Pop,
    Unary(String), Binary(String),
    Jump(usize), JumpIfFalse(usize),
    Closure(Rc<Function>, Vec<Capture>), Call(usize), Return,
    Print, Len, Push, Index,
}
#[derive(Clone, Debug)]
pub struct Instruction { pub op: Op, pub line: usize }
#[derive(Clone, Debug)]
pub struct Function {
    pub name: String,
    pub arity: usize,
    pub code: Vec<Instruction>,
}
