//! Reuse the public part of a worker's last observation, one stock at a time.
//! Every book mutation publishes a new version under the stock's write lock.
//! No worker borrows another worker's buffers or an account's private events.
use super::Shared;
use bot_api::{Observation, Side, Trade};
use std::sync::atomic::Ordering;

#[derive(Clone, Copy, Default)]
pub(super) struct Cursor {
    version: u64,
    tape_end: usize,
}

impl Shared<'_> {
    /// Call before releasing the book write lock, or during exclusive rewind.
    pub(super) fn book_changed(&self, stock: usize) {
        let version = &self.book_versions[stock];
        // The book lock serializes writers. Readers only need a publication
        // counter, never an atomic read-modify-write.
        version.store(version.load(Ordering::Relaxed) + 1, Ordering::Release);
    }

    pub(super) fn read_public(
        &self,
        seen: &mut [usize],
        obs: &mut Observation,
        cursors: &mut [Cursor],
    ) {
        let limit = self.cfg.market.trade_tape_limit;
        let depth = self.rules.book_depth;
        for (s, cursor) in cursors.iter_mut().enumerate() {
            let version = self.book_versions[s].load(Ordering::Acquire);
            // At the same book version, equal-length suffixes of the public
            // tape are identical. Cursors include archived executions.
            if cursor.version == version
                && cursor.tape_end.saturating_sub(seen[s]).min(limit) == obs.trades[s].len()
            {
                if self.audit_enabled {
                    self.audit_reuse(s, *cursor, seen[s], obs);
                }
                seen[s] = cursor.tape_end;
                continue;
            }
            let m = self.markets[s].read();
            cursor.version = self.book_versions[s].load(Ordering::Relaxed);
            let book = &mut obs.books[s];
            m.depth_into(Side::Buy, depth, &mut book.bids);
            m.depth_into(Side::Sell, depth, &mut book.asks);
            book.last = m.last;
            book.mark = m.mark;
            let recent = m.unseen_trades(&mut seen[s], limit);
            cursor.tape_end = seen[s];
            obs.trades[s].clear();
            obs.trades[s].extend(recent.iter().map(|e| Trade {
                tick: e.tick,
                price: e.price,
                qty: e.qty,
                aggressor: e.aggressor,
            }));
        }
    }

    #[cold]
    fn audit_reuse(&self, s: usize, cursor: Cursor, mut seen: usize, obs: &Observation) {
        let m = self.markets[s].read();
        // A concurrent writer may have published a later state since the hit.
        if self.book_versions[s].load(Ordering::Relaxed) != cursor.version {
            return;
        }
        let book = &obs.books[s];
        assert_eq!((book.last, book.mark), (m.last, m.mark));
        let depth = self.rules.book_depth;
        assert!(m
            .price_levels(Side::Buy)
            .rev()
            .take(depth)
            .map(|(p, q, _)| (p, q))
            .eq(book.bids.iter().map(|l| (l.price, l.qty))));
        assert!(m
            .price_levels(Side::Sell)
            .take(depth)
            .map(|(p, q, _)| (p, q))
            .eq(book.asks.iter().map(|l| (l.price, l.qty))));
        let recent = m.unseen_trades(&mut seen, self.cfg.market.trade_tape_limit);
        assert_eq!(seen, cursor.tape_end);
        assert!(recent
            .iter()
            .map(|t| (t.tick, t.price, t.qty, t.aggressor))
            .eq(obs.trades[s]
                .iter()
                .map(|t| (t.tick, t.price, t.qty, t.aggressor))));
    }
}
