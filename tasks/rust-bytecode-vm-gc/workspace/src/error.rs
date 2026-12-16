use std::fmt;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct StackFrame {
    pub function: String,
    pub line: usize,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum VmError {
    Compile { message: String, line: usize },
    Runtime { message: String, trace: Vec<StackFrame> },
}

impl fmt::Display for VmError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Compile { message, line } => write!(f, "line {line}: {message}"),
            Self::Runtime { message, trace } => {
                writeln!(f, "{message}")?;
                for frame in trace.iter().rev() {
                    writeln!(f, "  at {}:{}", frame.function, frame.line)?;
                }
                Ok(())
            }
        }
    }
}
impl std::error::Error for VmError {}

pub(crate) fn compile_error(line: usize, message: impl Into<String>) -> VmError {
    VmError::Compile { message: message.into(), line }
}
