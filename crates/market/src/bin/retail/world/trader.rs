//! Common five-wave pressure test, plus two finite-capital liquidation strategies.
use super::*;
#[derive(Debug, Clone, Copy, PartialEq)]
pub(super) enum Strategy {
    Idle,
    Pulse,
    Shock(i64),
    Even,
    Adaptive,
}
#[derive(Clone, Serialize, Default)]
pub(super) struct Desk {
    capital: i64,
    pub opened: i64,
    pub closed: i64,
    entry_value: i64,
    exit_value: i64,
    pub fees: f64,
    pub margin_events: i64,
    pub residual: i64,
    pub net_mark: f64,
    pub net_flat: Option<f64>,
    pub max_drawdown: f64,
    peak: f64,
    #[serde(skip)]
    halted: bool,
}
impl Desk {
    fn mark(&mut self, w: &World) {
        let a = &w.a[0];
        self.residual = a.pos;
        self.net_mark = (w.book.last * a.pos - a.ledger) as f64 - self.fees;
        self.peak = self.peak.max(self.net_mark);
        self.max_drawdown = self.max_drawdown.max(self.peak - self.net_mark);
        self.net_flat = (a.pos == 0 && self.opened > 0).then_some(self.net_mark);
    }
}
pub(super) struct Pilot {
    pub style: Strategy,
    pub desk: Desk,
    start: i64,
    due: i64,
    sign: i64,
    size: i64,
}
impl Pilot {
    pub fn new(style: Strategy, job: Job) -> Self {
        Self {
            style,
            desk: Desk {
                capital: job.capital,
                ..Desk::default()
            },
            start: 0,
            due: 0,
            sign: job.direction,
            size: job.dose,
        }
    }
    pub fn finish(&mut self, w: &World) {
        self.desk.mark(w);
    }
    pub fn act(&mut self, w: &mut World, minute: usize, slot: usize) {
        if self.style == Strategy::Idle {
            return;
        }
        if let Strategy::Shock(lots) = self.style {
            if minute == 60 && slot < 5 {
                // Five IOC slices. Retry any debt within the ten seconds,
                // at most three ticks through the current opposing best.
                let due = lots * (slot as i64 + 1) / 5;
                let debt = due - w.a[0].pos * self.sign;
                let side = if self.sign > 0 { Sell } else { Buy };
                if let Some(px) = w.book.best(side).filter(|_| debt > 0) {
                    w.submit(
                        0,
                        self.sign * debt,
                        (px + 3 * self.sign).max(1),
                        false,
                        Reason::Normal,
                    );
                }
            }
            return;
        }
        let i = minute * 30 + slot;
        let pos = w.a[0].pos * self.sign;
        let entry = (60..310).contains(&minute) && (minute - 60) % 50 < 30;
        let finite = self.style != Strategy::Pulse;
        let exit = finite && minute >= 310;
        if finite {
            self.desk.mark(w);
        }
        let equity = self.desk.capital as f64 + self.desk.net_mark;
        let margin = (w.book.last / 10).max(1);
        let over = finite && pos > 0 && (pos * margin) as f64 > equity;
        if over {
            self.desk.margin_events += 1;
            self.desk.halted = true;
        }
        if !entry && !exit && !self.desk.halted {
            return;
        }
        let progress = if exit {
            i - 310 * 30
        } else {
            ((minute.saturating_sub(60)) % 50) * 30 + slot
        };
        let selling = exit || self.desk.halted;
        if progress == 0 {
            self.start = pos;
            self.due = if selling { 0 } else { pos + self.size };
        }
        let sign = if selling { -self.sign } else { self.sign };
        let Some((price, depth, _)) = (if sign > 0 {
            w.book.price_levels(Sell).next()
        } else {
            w.book.price_levels(Buy).next_back()
        }) else {
            return;
        };
        let mut lots = if self.desk.halted || minute >= 460 {
            pos
        } else {
            let duration = if exit { 150 * 30 } else { 30 * 30 };
            let desired = (self.due - self.start).abs();
            let filled = (pos - self.start).abs();
            let plan = desired * (progress as i64 + 1) / duration;
            let mut want = (plan - filled).max(0);
            // Only visible prices and the opposite queue affect execution. Stay
            // near the same time schedule; sweep the remainder at the deadline.
            if self.style == Strategy::Adaptive && progress + 1 < duration as usize {
                let step = (desired / duration).max(1);
                if depth < step && filled + step * 3 >= plan {
                    want = 0;
                } else if depth >= 4 * step {
                    want = (plan + 3 * step - filled).max(0).min(depth / 2);
                }
            }
            want.min((pos - self.due).abs())
        };
        if selling {
            lots = lots.min(pos);
        }
        if lots <= 0 {
            return;
        }
        let limit = if finite && !self.desk.halted && minute < 460 {
            // Bound new risk at the most adverse permitted execution; include
            // the one-way fee even if the order would use the last margin lot.
            let limit = (price + sign * 2).max(1);
            if !selling {
                let adverse = (self.sign * (price - w.book.last)).min(0) * pos;
                let stressed = (equity + adverse as f64).floor() as i64;
                let per_lot = (price.max(limit).max(w.book.last) / 10).max(1);
                let room = ((stressed - per_lot * pos).max(0) * 2)
                    / (2 * per_lot + 1 + 2 * (price - limit).abs());
                lots = lots.min(room).min(5 * self.size - pos);
            }
            limit
        } else if sign > 0 {
            i64::MAX
        } else {
            1
        };
        if lots <= 0 {
            return;
        }
        let before = w.a[0].ledger;
        w.submit(0, sign * lots, limit, false, Reason::Normal);
        let filled = (pos - w.a[0].pos * self.sign).abs();
        let cost = (w.a[0].ledger - before).abs();
        if selling {
            self.desk.closed += filled;
            self.desk.exit_value += cost;
        } else {
            self.desk.opened += filled;
            self.desk.entry_value += cost;
        }
        if finite {
            self.desk.fees += 0.5 * filled as f64;
        }
        self.desk.mark(w);
    }
}
