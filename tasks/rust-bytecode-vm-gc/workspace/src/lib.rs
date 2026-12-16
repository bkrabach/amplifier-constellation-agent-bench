//! A small bytecode language with arena objects and lexical closures.
mod ast;
mod compiler;
mod error;
mod heap;
mod lexer;
mod opcode;
mod parser;
mod vm;

pub use error::{StackFrame, VmError};
pub use heap::{GcStats, ObjId, Value};
pub use vm::{Vm, VmConfig};
