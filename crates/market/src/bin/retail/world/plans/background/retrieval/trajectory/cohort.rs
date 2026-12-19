//! Parent dates are fixed until the parent's own close. Each child can see
//! only the corresponding prefix at its current offset within those dates.
use super::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Coupling {
    Shared,
    Adaptive,
    Volume,
    Nested,
    Flex,
}

#[derive(Clone, Copy, Default)]
pub(super) struct Pool {
    rows: [usize; WIDTH],
    count: usize,
}

impl Pool {
    pub(super) fn new(head: &Head, index: usize, choices: &[Hit; WIDTH]) -> Self {
        let mut p = Self::default();
        let limit = match head.seconds {
            1800 => WIDTH,
            300 => 16,
            60 => 8,
            _ => 0,
        };
        if limit == 0 {
            return p;
        }
        p.rows[0] = index;
        p.count = 1;
        // The selected date is always present, even after a continuation.
        for &(_, row, day) in choices {
            if p.count == limit || row == usize::MAX {
                break;
            }
            if day != head.source(index).day {
                p.rows[p.count] = row;
                p.count += 1;
            }
        }
        p
    }
}

#[derive(Clone, Copy, Serialize)]
pub(super) struct Link {
    parent_row: usize,
    via: Option<usize>,
    offset: usize,
    aligned_row: usize,
    options: usize,
    best2: i32,
    #[serde(skip_serializing_if = "Option::is_none")]
    deviation: Option<Reason>,
}

pub struct Scope<'a> {
    mode: Coupling,
    parent: &'a Head,
    pool: Pool,
    offset: usize,
}

impl<'a> Scope<'a> {
    pub(in super::super) fn new(
        mode: Coupling,
        parent: &'a Head,
        cursor: &Cursor,
        offset: usize,
    ) -> Option<Self> {
        (cursor.pool.count != 0).then_some(Self {
            mode,
            parent,
            pool: cursor.pool,
            offset,
        })
    }
    fn child(&self, i: usize) -> usize {
        self.parent.children[self.pool.rows[i]][self.offset]
    }
    pub(super) fn candidates(
        self,
        head: &Head,
        key: &Key,
        q: &Curve,
        mode: HistoryMode,
        last: [i64; 3],
        atr20: i64,
    ) -> Local<'a> {
        let mut hits = [EMPTY; WIDTH];
        // Compare the child's newly closed candle to the corresponding
        // *completed* part of the frozen parent. No future child is graded.
        let deviation = if self.mode == Coupling::Adaptive && self.offset > 0 {
            let previous = self.parent.children[self.pool.rows[0]][self.offset - 1];
            divergence(last, head.source(previous).ohlcv, atr20)
        } else {
            None
        };
        let count = if matches!(self.mode, Coupling::Shared | Coupling::Adaptive) {
            1
        } else {
            self.pool.count
        };
        for (i, h) in hits.iter_mut().take(count).enumerate() {
            let j = self.child(i);
            *h = (
                total(distance(key, &head.stored_key(j)), head.macd2(q, j), mode),
                j,
                head.source(j).day,
            );
        }
        hits[..count].sort_unstable();
        Local {
            deviation,
            scope: self,
            hits,
            count,
        }
    }
}

pub(super) struct Local<'a> {
    scope: Scope<'a>,
    deviation: Option<Reason>,
    pub(super) hits: [Hit; WIDTH],
    count: usize,
}

fn select(
    mode: Coupling,
    hits: &[Hit],
    rank: usize,
    cutoff: i32,
    carry: Option<usize>,
) -> Option<(usize, Reason)> {
    if mode == Coupling::Shared {
        return Some((hits[0].1, Reason::Shared));
    }
    let within = hits.partition_point(|h| h.0 <= cutoff);
    if mode == Coupling::Flex && within == 0 {
        return None;
    }
    if let Some(next) = carry.filter(|j| hits[..within].iter().any(|h| h.1 == *j)) {
        return Some((next, Reason::Continue));
    }
    let count = if within == 0 { hits.len() } else { within };
    // Reuse the original 0..7 random rank. No extra draws on one branch.
    Some((hits[rank * count.min(3) / K].1, Reason::Nested))
}

impl Local<'_> {
    pub(super) fn choose(
        &self,
        rank: usize,
        cutoff: i32,
        carry: Option<usize>,
    ) -> Option<(usize, Reason)> {
        if self.scope.mode == Coupling::Adaptive {
            return (self.deviation.is_none() && self.hits[0].0 <= cutoff)
                .then_some((self.hits[0].1, Reason::Shared));
        }
        select(
            self.scope.mode,
            &self.hits[..self.count],
            rank,
            cutoff,
            carry,
        )
    }
    pub(super) fn describe(&self, row: usize, reason: Reason) -> Link {
        let s = &self.scope;
        let via = if reason == Reason::Reopen {
            None
        } else {
            (0..self.count)
                .find(|&j| s.child(j) == row)
                .map(|j| s.pool.rows[j])
        };
        Link {
            parent_row: s.pool.rows[0],
            via,
            offset: s.offset,
            aligned_row: s.child(0),
            options: self.count,
            best2: self.hits[0].0,
            deviation: self.deviation,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn independent_fallback_and_restricted_continuations() {
        let hits = [(10, 12, 1), (20, 18, 2), (30, 21, 3)];
        for rank in 0..K {
            assert_eq!(
                select(Coupling::Shared, &hits[..1], rank, 1, Some(18)),
                Some((12, Reason::Shared))
            );
            assert_eq!(select(Coupling::Flex, &hits, rank, 9, None), None);
            assert_eq!(
                select(Coupling::Flex, &hits, rank, 10, Some(18)),
                Some((12, Reason::Nested))
            );
            assert_eq!(
                select(Coupling::Nested, &hits, rank, 20, Some(18)),
                Some((18, Reason::Continue))
            );
            assert_eq!(
                select(Coupling::Nested, &hits, rank, 10, Some(37)),
                Some((12, Reason::Nested))
            );
        }
        assert_eq!(
            select(Coupling::Nested, &hits, 7, 1, None),
            Some((21, Reason::Nested))
        );
    }
}
