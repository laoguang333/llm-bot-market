//! Registration order is permanent; the last column is the frozen development choice.
use super::desk::Decision;
mod a021;
mod a022;
mod a023;
mod a024;
mod a025;
mod a026;
mod a027;
mod a028;
mod a029;
mod a030;
mod a031;
mod a032;
mod a033;
mod a034;

pub(super) const POLICIES: &[(Decision, i64)] = &[
    (a021::decide, 2),
    (a022::decide, 2),
    (a023::decide, 2),
    (a024::decide, 2),
    (a025::decide, 2),
    (a026::decide, 2),
    (a027::decide, 2),
    (a028::decide, 2),
    (a029::decide, 2),
    (a030::decide, 1),
    (a031::decide, 2),
    (a032::decide, 1),
    (a033::decide, 1),
    (a034::decide, 2),
];
