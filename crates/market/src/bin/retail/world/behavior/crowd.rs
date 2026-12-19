//! Every fifth ordinary opportunity *in expectation*. No extra clock,
//! order or volume injection. Each selected seat keeps its opening account.
use super::*;
mod audit;
#[cfg(test)]
pub(in crate::retail::world) mod probe;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Motive {
    Chase,
    Stop,
    Bank,
    Margin,
    Rotate,
    BidOffer,
    Passive,
}

const NAMES: [&str; 7] = [
    "chase", "stop", "bank", "margin", "rotate", "quote", "passive",
];

#[derive(Default, Clone)]
struct Totals {
    // In each row the two numbers are actual buys and actual sells.
    filled: [[i64; 2]; 7],
    against_player: [[i64; 2]; 7],
    decisions: usize,
}

impl Totals {
    fn record(&mut self, why: Motive, signed: i64, player: bool) {
        let row = why as usize;
        let side = usize::from(signed < 0);
        self.filled[row][side] += signed.abs();
        if player {
            self.against_player[row][side] += signed.abs();
        }
    }
}

#[derive(Clone)]
struct Seat {
    lag: usize,
    trigger: i64,
    stop: f32,
    target: f32,
    patience: u16,
    impulse: f32,
    previous: i64,
    best: f32,
    age: u16,
    cooldown: u8,
    mark_at_start: i64,
    lots_at_start: i64,
    traded: i64,
}

#[derive(Clone, Copy)]
struct Wallet {
    position: i64,
    // Per contract, in ticks, before fees.
    gain: f32,
    cap: i64,
}

#[derive(Debug)]
struct Request {
    signed: i64,
    why: Motive,
    limit: i64,
}

impl Seat {
    fn new(a: &Account, last: i64, unit: i64, rng: &mut ChaCha8Rng) -> Self {
        Self {
            lag: rng.gen_range(1..=7),
            trigger: (unit * rng.gen_range(5..=15) / 10).max(2),
            stop: unit as f32 * rng.gen_range(0.75..3.25),
            target: unit as f32 * rng.gen_range(0.6..2.4),
            patience: rng.gen_range(3..=12),
            impulse: rng.gen_range(0.15..0.85),
            previous: a.pos,
            best: a.pnl(last).max(0.),
            age: 0,
            cooldown: 0,
            mark_at_start: a.pos * last - a.ledger,
            lots_at_start: 0,
            traded: 0,
        }
    }

    // Only one order outstanding between decisions. Even if a passive order
    // fills several times, all of its fills have the same sign. Settle it
    // before placing the next one, and active fills immediately afterwards.
    fn settle(&mut self, pos: i64) {
        if self.previous.signum() != pos.signum() {
            self.age = 0;
            self.best = 0.;
            if pos == 0 {
                self.cooldown = 1;
            }
        }
        self.traded += (pos - self.previous).abs();
        self.previous = pos;
    }

    fn wallet(&self, a: &Account, last: i64) -> Wallet {
        let equity2 = 2 * (40_000 + a.pos * last - a.ledger) - self.traded;
        Wallet {
            position: a.pos,
            gain: a.pnl(last),
            cap: (equity2 / (2 * (last / 10).max(1))).clamp(0, 36),
        }
    }

    // A decision receives a private account snapshot and delayed public
    // prints. No minute counter or access to World, the book or other seats.
    fn choose(&mut self, x: Signal, a: Wallet, draws: [u32; 4]) -> Option<Request> {
        let [coin, size, direction, offset] = draws;
        let u = (coin >> 8) as f32 / 16_777_216.;
        let pos = a.position;
        let side = pos.signum();
        if pos != 0 {
            self.age = self.age.saturating_add(1);
            self.best = self.best.max(a.gain);
            let adverse = side * x.swing <= -self.trigger;
            let tight = pos.abs() * 5 >= a.cap * 4;
            let stop = self.stop * if tight { 0.6 } else { 1. };
            let trailing = self.best - a.gain >= self.target * 0.45;
            let (why, lots) = if pos.abs() > a.cap {
                (Motive::Margin, pos.abs())
            } else if a.gain <= -stop && (adverse || tight || a.gain <= -2. * stop) {
                // Forced sales, long stops and short covering cannot open
                // fresh exposure, even after a gap through the threshold.
                (
                    Motive::Stop,
                    if adverse || tight {
                        pos.abs()
                    } else {
                        (pos.abs() + 1) / 2
                    },
                )
            } else if a.gain > 0.
                && ((a.gain >= self.target && u < 0.6) || (self.best >= self.target && trailing))
            {
                (Motive::Bank, (pos.abs() + 1) / 2)
            } else if self.age >= self.patience && u < 0.4 {
                (Motive::Rotate, pos.abs().min(4))
            } else {
                return None;
            };
            return Some(Request {
                why,
                signed: -side * lots,
                limit: if side > 0 { 1 } else { i64::MAX },
            });
        }
        if self.cooldown > 0 {
            self.cooldown -= 1;
            return None;
        }
        if a.cap == 0 {
            return None;
        }
        let sign = x.swing.signum();
        let hot = x.swing.abs() >= self.trigger
            && sign * x.fast >= (self.trigger / 3).max(1)
            && (x.activity >= 1.2 || x.imbalance * sign as f32 > 0.18);
        let (why, sign, qty, distance) = if hot && u < self.impulse {
            (
                Motive::Chase,
                sign,
                2 + i64::from(size % 5),
                (x.unit / 2).max(2),
            )
        } else if u < 0.38 {
            // An uncommitted bid or offer can become the inventory that
            // later faces a stop. No virtual positions or guaranteed fills.
            let sign = if direction & 1 == 1 { 1 } else { -1 };
            (
                Motive::BidOffer,
                sign,
                1 + i64::from(size % 5),
                -(i64::from(offset) % x.unit),
            )
        } else {
            return None;
        };
        Some(Request {
            why,
            signed: sign * qty.min(a.cap),
            limit: (x.last + sign * distance).max(1),
        })
    }
}

#[derive(Clone)]
pub(in crate::retail::world) struct Crowd {
    tape: Tape,
    seats: Vec<Option<Seat>>,
    totals: Totals,
    opening: usize,
    check: Option<Box<audit::Check>>,
    #[cfg(test)]
    pub(in crate::retail::world) probe: Option<Box<probe::Probe>>,
}

impl Crowd {
    pub(in crate::retail::world) fn new(w: &World, retail: usize, unit: f32, audit: bool) -> Self {
        let tape = Tape::new(unit, w.book.last);
        // Independent of market seed and alignment. One random account per
        // five, including among the more frequently sampled first decile.
        let mut rng = ChaCha8Rng::seed_from_u64(0x2f1f_bc69_cc67_983a);
        let mut seats = vec![None; retail + 1];
        for start in (1..=retail).step_by(5) {
            let id = start + rng.gen_range(0..5);
            seats[id] = Some(Seat::new(&w.a[id], w.book.last, tape.unit, &mut rng));
        }
        Self {
            tape,
            opening: 0,
            #[cfg(test)]
            probe: None,
            check: audit.then(|| Box::new(audit::Check::new(w, &seats))),
            seats,
            totals: Totals::default(),
        }
    }

    // Only measurement restarts. Fees continue to affect solvency, and
    // entry costs, ages, cooldowns, resting orders and rolling prints carry.
    pub(in crate::retail::world) fn begin_session(&mut self, w: &World) {
        self.opening = self.tape.cursor;
        self.totals = Totals::default();
        for (id, s) in self.seats.iter_mut().enumerate() {
            if let Some(seat) = s {
                let a = &w.a[id];
                seat.mark_at_start = a.pos * w.book.last - a.ledger;
                seat.lots_at_start = seat.traded;
            }
        }
        if let Some(check) = &mut self.check {
            check.clear_examples();
        }
    }

    pub(in crate::retail::world) fn decide(
        &mut self,
        w: &mut World,
        id: usize,
        r: [u32; 6],
    ) -> Option<bool> {
        let seat = self.seats[id].as_mut()?;
        self.totals.decisions += 1;
        let a = &w.a[id];
        seat.settle(a.pos);
        let own = seat.wallet(a, w.book.last);
        let signal = self.tape.read(seat.lag);
        #[cfg(test)]
        if let Some(probe) = &mut self.probe {
            probe.opportunity(id, seat, signal, own);
        }
        let Some(mut order) = seat.choose(signal, own, [r[2], r[3], r[4], r[5]]) else {
            return Some(false);
        };
        let rest = order.why == Motive::BidOffer;
        if own.position == 0 {
            // The broker reserves the one-way fee and worst permitted mark
            // difference, including on the resting part of a new position.
            let equity2 = (40_000 - a.ledger) * 2 - seat.traded;
            let margin = (order.limit.max(w.book.last) / 10).max(1);
            let adverse = ((order.limit - w.book.last) * order.signed.signum()).max(0);
            let room = equity2.max(0) / (2 * (margin + adverse) + 1);
            order.signed = order.signed.signum() * order.signed.abs().min(room);
            if order.signed == 0 {
                return Some(false);
            }
        }
        #[cfg(test)]
        if let Some(probe) = &mut self.probe {
            if probe.withhold(id, &order) {
                return Some(false);
            }
        }
        let why = match order.why {
            Motive::Margin => Reason::Margin,
            Motive::Stop => Reason::Guard,
            Motive::Bank => Reason::Profit,
            _ => Reason::Normal,
        };
        let receipt = self.check.as_ref().map(|_| audit::Snapshot {
            id,
            at: self.tape.cursor - self.opening + 1,
            own,
            signal,
            lag: seat.lag,
            mark: w.book.last,
            avg: a.avg,
            ledger: a.ledger,
        });
        let first = w.book.tape.len();
        let seq = w.seq;
        w.submit(id, order.signed, order.limit, rest, why);
        seat.settle(w.a[id].pos);
        #[cfg(test)]
        if let Some(probe) = &mut self.probe {
            probe.settle(id, order.why, own.position, w.a[id].pos);
        }
        if let (Some(check), Some(input)) = (&mut self.check, receipt) {
            check.record(&order, input, &w.a[id], &w.book.tape[first..]);
        }
        for e in &w.book.tape[first..] {
            self.totals
                .record(order.why, order.signed.signum() * e.qty, e.maker == 0);
        }
        Some(w.seq != seq)
    }

    pub(in crate::retail::world) fn observe(&mut self, w: &World) {
        if let Some(check) = &mut self.check {
            check.replay(&w.book.tape);
        }
        self.tape.push(w.book.last, &w.book.tape);
        for e in &w.book.tape {
            let id = e.maker as usize;
            if let Some(Some(seat)) = self.seats.get_mut(id) {
                seat.settle(w.a[id].pos);
                let signed = if e.aggressor == Buy { -e.qty } else { e.qty };
                self.totals.record(Motive::Passive, signed, e.taker == 0);
            }
        }
    }

    pub(in crate::retail::world) fn audit(&self, w: &World) -> Result<()> {
        let mut lots = 0;
        for (id, seat) in self.seats.iter().enumerate() {
            if let Some(s) = seat {
                ensure!(s.previous == w.a[id].pos, "unsettled crowd seat");
                if let Some(check) = &self.check {
                    check.verify(id, &w.a[id], s)?;
                }
                lots += s.traded - s.lots_at_start;
            }
        }
        ensure!(
            lots == self.totals.filled.iter().flatten().sum::<i64>(),
            "crowd fill accounting"
        );
        Ok(())
    }

    pub(in crate::retail::world) fn counts(&self) -> [[i64; 2]; 7] {
        self.totals.filled
    }

    // Used only in offline measurements or after the session has ended.
    pub(in crate::retail::world) fn report(&self, w: &World) -> Value {
        let mut accounts = 0;
        let mut active = 0;
        let mut wins = 0;
        let mut marked = 0.;
        let mut residual = 0;
        for (id, seat) in self.seats.iter().enumerate() {
            if let Some(s) = seat {
                let a = &w.a[id];
                let pnl = (a.pos * w.book.last - a.ledger - s.mark_at_start) as f64
                    - 0.5 * (s.traded - s.lots_at_start) as f64;
                accounts += 1;
                active += i64::from(s.traded > s.lots_at_start);
                wins += i64::from(pnl > 0.);
                marked += pnl;
                residual += a.pos.abs();
            }
        }
        let rows = |counts: [[i64; 2]; 7]| {
            NAMES
                .into_iter()
                .zip(counts)
                .map(|(name, row)| (name.to_string(), json!(row)))
                .collect::<serde_json::Map<_, _>>()
        };
        let mut out = json!({"accounts":accounts, "active":active, "positive_mark":wins,
              "net_mark":marked, "gross_inventory":residual, "decisions":self.totals.decisions,
              "fills":rows(self.totals.filled), "against_player":rows(self.totals.against_player)});
        if let Some(check) = &self.check {
            out["examples"] = json!(check.examples());
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn seat() -> Seat {
        Seat::new(
            &Account::default(),
            START,
            4,
            &mut ChaCha8Rng::seed_from_u64(0),
        )
    }
    fn move_to(sign: i64) -> Signal {
        Signal {
            last: START + sign * 18,
            unit: 4,
            fast: sign * 10,
            swing: sign * 18,
            drift: sign * 20,
            activity: 2.,
            imbalance: sign as f32 * 0.5,
        }
    }

    #[test]
    fn one_tape_supports_distinct_actions_from_private_accounts() {
        let mut s = seat();
        for sign in [-1, 1] {
            let x = move_to(sign);
            for (position, gain, cap, motive, side) in [
                (0, 0., 2, Motive::Chase, sign),
                (-sign * 3, -19., 36, Motive::Stop, sign),
                (sign * 3, 19., 36, Motive::Bank, -sign),
                (-sign * 3, -0.5, 2, Motive::Margin, sign),
            ] {
                let r = s
                    .choose(
                        x,
                        Wallet {
                            position,
                            gain,
                            cap,
                        },
                        [0; 4],
                    )
                    .unwrap();
                assert_eq!((r.why, r.signed.signum()), (motive, side));
                assert!(r.signed.abs() <= if position == 0 { cap } else { position.abs() });
            }
        }
    }

    #[test]
    fn no_chase_without_confirmation_or_capital_and_no_instant_reentry() {
        let mut s = seat();
        let mut x = move_to(1);
        let flat = Wallet {
            position: 0,
            gain: 0.,
            cap: 4,
        };
        assert!(s.choose(x, Wallet { cap: 0, ..flat }, [0; 4]).is_none());
        x.activity = 0.7;
        x.imbalance = -0.2;
        assert_eq!(s.choose(x, flat, [0; 4]).unwrap().why, Motive::BidOffer);
        s.settle(-3);
        s.settle(0);
        assert!(s.choose(move_to(1), flat, [0; 4]).is_none());
        assert_eq!(s.traded, 6);
    }

    #[test]
    fn stressed_inventory_reduces_only_the_executable_lots_on_a_margin_call() -> Result<()> {
        // Isolate the broker from the usual small entry clips. A synthetic
        // inherited position exercises both directions and an empty book.
        for sign in [1, -1] {
            let mut w = World::new(28);
            w.bar = Bar::new(START);
            let mut c = Crowd::new(&w, N, 4., true);
            let id = c.seats.iter().position(Option::is_some).unwrap();
            let other = (1..=N).find(|&j| c.seats[j].is_none()).unwrap();
            w.submit(id, sign * 36, START, true, Reason::Normal);
            w.submit(0, -sign * 36, START, false, Reason::Normal);
            c.observe(&w);
            w.book.tape.clear();
            c.begin_session(&w);

            let px = START - sign * 260;
            w.submit(other, sign * 14, px, true, Reason::Normal);
            w.submit(0, -sign, px, false, Reason::Normal);
            assert_eq!(c.decide(&mut w, id, [0; 6]), Some(false));
            c.observe(&w);
            w.audit();
            c.audit(&w)?;
            let row = c.report(&w);
            assert_eq!(w.a[id].pos, sign * 23);
            assert_eq!(row["fills"]["margin"][usize::from(sign > 0)], 13);
            assert_eq!(row["fills"]["stop"], json!([0, 0]));
            assert_eq!(row["examples"][0]["order"], -sign * 36);
            assert_eq!(row["examples"][0]["filled"], -sign * 13);
            assert_eq!(row["gross_inventory"], 23);
        }
        Ok(())
    }

    #[test]
    fn passive_partial_fills_then_stop_in_same_slot_are_counted_once() -> Result<()> {
        let mut w = World::new(21);
        w.bar = Bar::new(START);
        let mut c = Crowd::new(&w, N, 4., true);
        let id = c.seats.iter().position(Option::is_some).unwrap();
        let other = c
            .seats
            .iter()
            .enumerate()
            .skip(1)
            .find(|(_, s)| s.is_none())
            .unwrap()
            .0;
        w.submit(id, -5, START, true, Reason::Normal);
        w.submit(0, 2, START, false, Reason::Normal);
        w.submit(other, 1, START, false, Reason::Normal);
        w.book.cancel(std::mem::take(&mut w.a[id].order));
        w.submit(other, -5, START + 41, true, Reason::Normal);
        w.submit(0, 1, START + 41, false, Reason::Normal);
        assert_eq!(c.decide(&mut w, id, [0; 6]), Some(false));
        c.observe(&w);
        c.audit(&w)?;
        w.audit();
        // This seat's delayed tape has not caught up with the jump. The
        // cost-based stop trims half, without tagging a full squeeze.
        assert_eq!(w.a[id].pos, -1);
        assert_eq!(c.totals.filled[Motive::Stop as usize], [2, 0]);
        assert_eq!(c.totals.filled[Motive::Passive as usize], [0, 3]);
        assert_eq!(c.totals.against_player[Motive::Passive as usize], [0, 2]);
        assert_eq!(c.seats[id].as_ref().unwrap().traded, 5);
        let cap = c.seats[id]
            .as_ref()
            .unwrap()
            .wallet(&w.a[id], w.book.last)
            .cap;
        c.begin_session(&w);
        c.audit(&w)?;
        let report = c.report(&w);
        assert_eq!(report["active"], 0);
        assert_eq!(report["net_mark"], 0.0);
        assert_eq!(report["gross_inventory"], 1);
        assert_eq!(report["examples"], json!([]));
        assert_eq!(
            c.seats[id]
                .as_ref()
                .unwrap()
                .wallet(&w.a[id], w.book.last)
                .cap,
            cap
        );
        w.book.tape.clear();
        c.decide(&mut w, id, [0; 6]);
        c.observe(&w);
        c.audit(&w)?;
        assert_eq!(c.report(&w)["active"], 1);
        assert_eq!(c.report(&w)["gross_inventory"], 0);
        assert_eq!(c.report(&w)["net_mark"], -0.5);
        Ok(())
    }
}
