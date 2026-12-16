use std::fmt;

/// Errors are values rather than panics: callers can abort or retry.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum MvccError {
    UnknownTransaction,
    WriteConflict,
    UnknownSavepoint,
    InvalidSavepoint,
    Io(String),
}

pub type Result<T> = std::result::Result<T, MvccError>;

impl fmt::Display for MvccError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::UnknownTransaction => write!(f, "transaction is not active"),
            Self::WriteConflict => write!(f, "write conflicts with another transaction"),
            Self::UnknownSavepoint => write!(f, "savepoint does not exist"),
            Self::InvalidSavepoint => write!(f, "savepoint name must not be empty"),
            Self::Io(message) => write!(f, "WAL I/O: {message}"),
        }
    }
}

impl std::error::Error for MvccError {}

impl From<std::io::Error> for MvccError {
    fn from(error: std::io::Error) -> Self {
        Self::Io(error.to_string())
    }
}