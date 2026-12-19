//! Optional behavioural participants. No calendar, bar phase, case, future
//! seed, opposing identity or other customer's cost enters either policy.
use super::*;
use market::book::TapeEntry;

mod crowd;
#[cfg(test)]
pub(super) use crowd::probe::{Block, Probe, Review};
pub(super) use crowd::Crowd;

// Non-aligned 7 / 23 / 71 second lookbacks, plus up to 3.5 s of private lag.
// Store cumulative signed and gross prints. A quiet slot is still a sample.
const FAST: usize = 14;
const SWING: usize = 46;
const SLOW: usize = 142;
const SIZE: usize = 160;

#[derive(Clone, Copy, Default, Debug)]
pub(super) struct Signal {
    pub last: i64,
    pub unit: i64,
    pub fast: i64,
    pub swing: i64,
    pub drift: i64,
    pub activity: f32,
    pub imbalance: f32,
}

#[derive(Clone, Copy, Default)]
struct Point {
    last: i64,
    lots: i64,
    signed: i64,
}

#[derive(Clone)]
pub(super) struct Tape {
    unit: i64,
    cursor: usize,
    points: [Point; SIZE],
}

impl Tape {
    pub(super) fn new(unit: f32, last: i64) -> Self {
        Self {
            unit: (unit.round() as i64).max(1),
            cursor: 0,
            points: [Point {
                last,
                ..Point::default()
            }; SIZE],
        }
    }

    pub(super) fn push(&mut self, last: i64, prints: &[TapeEntry]) {
        let mut p = self.points[self.cursor % SIZE];
        p.last = last;
        for e in prints {
            p.lots += e.qty;
            p.signed += if e.aggressor == Buy { e.qty } else { -e.qty };
        }
        self.cursor += 1;
        self.points[self.cursor % SIZE] = p;
    }

    pub(super) fn read(&self, lag: usize) -> Signal {
        debug_assert!(lag + SLOW < SIZE);
        let at = |n| self.points[(self.cursor + SIZE - n - lag) % SIZE];
        let (p, f, s, old) = (at(0), at(FAST), at(SWING), at(SLOW));
        let recent = p.lots - f.lots;
        let span = p.lots - old.lots;
        let activity = if self.cursor >= SLOW + lag && span > 0 {
            recent as f32 * SLOW as f32 / (FAST as f32 * span as f32)
        } else {
            1.
        };
        Signal {
            last: p.last,
            unit: self.unit,
            fast: p.last - f.last,
            swing: p.last - s.last,
            drift: p.last - old.last,
            activity,
            imbalance: (p.signed - f.signed) as f32 / recent.max(1) as f32,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn delayed_signal_uses_only_visible_trades_across_ring_wraps() {
        let mut t = Tape::new(4., 1000);
        for _ in 0..2 * SIZE + 1 {
            t.push(1000, &[]);
        }
        let print = TapeEntry {
            tick: 0,
            price: 1008,
            qty: 5,
            aggressor: Buy,
            taker: 0,
            maker: 1,
        };
        t.push(1008, &[print]);
        assert_eq!(t.read(1).fast, 0);
        assert_eq!(t.read(0).fast, 8);
        assert_eq!(t.read(0).imbalance, 1.);
        assert!(t.read(0).activity > 3.);
        for _ in 0..FAST {
            t.push(1008, &[]);
        }
        assert_eq!(t.read(0).fast, 0);
        assert_eq!(t.read(0).swing, 8);
        assert_eq!(t.read(0).imbalance, 0.);
        assert_eq!(t.read(1).fast, 8);
    }
}
