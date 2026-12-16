use crate::version::Versions;

/// Prune chains in place and return the number of physical versions removed.
/// Active snapshot identities are supplied by the database, not by readers.
pub(crate) fn collect(versions: &mut Versions, watermark: Option<u64>) -> usize {
    let _ = watermark;
    let before: usize = versions.values().map(Vec::len).sum();
    versions.retain(|_, chain| {
        if let Some(latest) = chain.pop() {
            chain.clear();
            if latest.value.is_some() {
                chain.push(latest);
            }
        }
        !chain.is_empty()
    });
    let after: usize = versions.values().map(Vec::len).sum();
    before - after
}