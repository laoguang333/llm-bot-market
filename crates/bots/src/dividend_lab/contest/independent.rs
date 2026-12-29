//! Registration order is permanent; the last column is the frozen development choice.
use super::desk::Decision;
mod a021;
mod a022;

pub(super) const POLICIES: &[(Decision, i64)] = &[
    (a021::decide, 2),
    (a022::decide, 2),
];
