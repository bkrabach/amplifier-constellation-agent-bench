//! A single-threaded, multi-transaction MVCC engine with a durable WAL.
//!
//! Transaction handles are lightweight identities; the database owns the
//! mutable write sets. Interleaving operations models concurrent clients
//! without introducing scheduler nondeterminism into storage tests.
mod db;
mod error;
mod gc;
mod lock_table;
mod snapshot;
mod tx;
mod version;
mod wal;

pub use db::Database;
pub use error::{MvccError, Result};
pub use snapshot::Snapshot;
pub use tx::Transaction;
pub use version::Version;