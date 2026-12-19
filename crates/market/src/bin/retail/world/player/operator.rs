//! An opt-in computer player. The driver has custody of the clock and order
//! gateway. The policy receives only public observations and its own account.
use super::*;
use behavior::{Signal, Tape};

#[derive(Default, Debug, Deserialize, Serialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub(super) enum Style {
    #[default]
    Manual,
    Random,
    Wait,
    Push,
    Follow,
    Fade,
    Ambush,
    Nudge,
    FarRandom,
}

impl Style {
    fn patient(self) -> bool {
        matches!(self, Self::Ambush | Self::Nudge | Self::FarRandom)
    }
}

#[derive(Default, Debug, Deserialize, Serialize, Clone, Copy)]
#[serde(deny_unknown_fields)]
pub(super) struct Roles {
    pub(super) crowd: bool,
    pub(super) operator: Style,
}

#[derive(Default, Debug, Serialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Stage {
    #[default]
    Scan,
    Build,
    Test,
    Offer,
    Exit,
    Pause,
}

#[derive(Clone, Copy)]
struct Screen {
    signal: Signal,
    bid: i64,
    ask: i64,
    position: i64,
    average: f64,
}

impl Screen {
    fn cross(self, qty: i64, slip: i64) -> Option<i64> {
        let px = if qty > 0 { self.ask } else { self.bid };
        (px > 0).then(|| (px + qty.signum() * slip).max(1))
    }

    fn join(self, sign: i64) -> Option<i64> {
        let px = if sign > 0 { self.bid } else { self.ask };
        (px > 0).then_some(px)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Action {
    Keep,
    Cancel,
    Order {
        signed: i64,
        limit: i64,
        rest: bool,
        tag: &'static str,
    },
}

fn sweep(book: Screen, signed: i64, slip: i64, tag: &'static str) -> Action {
    match book.cross(signed, slip) {
        Some(limit) if signed != 0 => Action::Order {
            signed,
            limit,
            rest: false,
            tag,
        },
        _ => Action::Cancel,
    }
}

const BASE: i64 = 36;
const CLIP: i64 = 24;
const TEST_ORDERS: u16 = 5;
const MAX_POSITION: i64 = BASE + CLIP * TEST_ORDERS as i64;

#[derive(Default, Clone)]
struct Policy {
    style: Style,
    stage: Stage,
    side: i64,
    left: u16,
    reserve: i64,
}

impl Policy {
    fn pause(&mut self, draw: u32) -> Action {
        self.stage = Stage::Pause;
        self.left = if self.style.patient() {
            3 + (draw % 7) as u16
        } else {
            9 + (draw % 19) as u16
        };
        Action::Cancel
    }

    // No absolute time, bar boundary, history cursor, opponent IDs or
    // exchange RNG. Durations below count irregular private observations.
    fn decide(&mut self, screen: Screen, draw: u32) -> Action {
        let x = screen.signal;
        let pos = screen.position;
        let held = pos.abs();
        if self.stage == Stage::Pause {
            self.left -= 1;
            if self.left > 0 {
                return Action::Keep;
            }
            self.stage = Stage::Scan;
        }
        if self.stage == Stage::Scan {
            let dir = x.swing.signum();
            let signal = x.swing.abs() >= x.unit.max(3)
                && dir * x.fast >= (x.unit / 3).max(1)
                && dir * x.drift >= -x.unit
                && (x.activity >= 1.15 || x.imbalance * dir as f32 >= 0.2);
            if !signal {
                return Action::Keep;
            }
            self.side = match self.style {
                // The low bits set the waiting time. Reusing their parity
                // for direction would give the two sides different waits.
                Style::Random | Style::FarRandom => {
                    if draw >> 31 == 0 {
                        -1
                    } else {
                        1
                    }
                }
                Style::Fade | Style::Ambush | Style::Nudge => -dir,
                Style::Manual => return Action::Keep,
                _ => dir,
            };
            self.stage = Stage::Build;
            self.left = 4 + (draw % 4) as u16;
            if self.style.patient() {
                // Wait for a further dislocation. Make one absolute offer
                // from a completed snapshot and never chase while waiting.
                self.left = 7 + (draw % 6) as u16;
                let anchor = screen.join(self.side).unwrap_or(x.last);
                let basis = if self.side * (anchor - x.last) < 0 {
                    anchor
                } else {
                    x.last
                };
                self.reserve = (basis - self.side * (3 * x.unit / 2).max(4)).max(1);
            }
        }
        let gain = self.side as f64 * (x.last as f64 - screen.average);
        if held > 0 && gain < -(2 * x.unit).max(7) as f64 {
            self.stage = Stage::Exit;
        }
        if self.stage == Stage::Build {
            if held < BASE && self.left > 0 && (!self.style.patient() || held == 0) {
                self.left -= 1;
                let signed = self.side * (BASE - held);
                if self.style.patient() {
                    return Action::Order {
                        signed,
                        limit: self.reserve,
                        rest: true,
                        tag: "reserve",
                    };
                }
                if self.style == Style::Follow {
                    return sweep(screen, signed, 2, "follow");
                }
                // A passive order keeps its time priority while the best
                // price and our unfilled target are unchanged.
                return match screen.join(self.side) {
                    Some(limit) => Action::Order {
                        signed,
                        limit,
                        rest: true,
                        tag: "build",
                    },
                    None => Action::Cancel,
                };
            }
            if held == 0 {
                return self.pause(draw);
            }
            // Both matched policies spend the same number of opportunities
            // in this stage. Only one of them sends additional orders.
            self.stage = Stage::Test;
            self.left = if held >= BASE / 2 && matches!(self.style, Style::Wait | Style::Push) {
                TEST_ORDERS
            } else if self.style.patient() && held >= 12 {
                2
            } else {
                0
            };
        }
        if held == 0 {
            return self.pause(draw);
        }
        if self.stage == Stage::Test {
            if self.left > 0 {
                self.left -= 1;
                if self.style == Style::Push {
                    return sweep(screen, self.side * CLIP, 3, "push");
                }
                if self.style == Style::Nudge {
                    return sweep(screen, self.side * 3, 1, "nudge");
                }
                return Action::Cancel;
            }
            self.stage = Stage::Offer;
            self.left = 17 + (draw % 13) as u16;
        }
        if self.stage == Stage::Offer && self.left > 0 {
            self.left -= 1;
            let mut limit =
                (screen.average + self.side as f64 * x.unit.max(3) as f64).round() as i64;
            if let Some(best) = screen.join(-self.side) {
                if self.left <= 6 || self.side * (best - limit) > 0 {
                    limit = best;
                }
            }
            return Action::Order {
                signed: -pos,
                limit: limit.max(1),
                rest: true,
                tag: "offer",
            };
        }
        self.stage = Stage::Exit;
        sweep(screen, -pos, 4, "exit")
    }
}

#[derive(Clone)]
pub(super) struct Operator {
    policy: Policy,
    tape: Tape,
    gate: ChaCha8Rng,
    until: usize,
    pub(super) rejected: usize,
    forced: bool,
    rounds: usize,
    wins: usize,
    flat_net: f64,
}

impl Operator {
    pub(super) fn new(style: Style, job: Job, unit: f32, last: i64) -> Option<Self> {
        if style == Style::Manual {
            return None;
        }
        // Different stream from exchange draws. Every style uses the exact
        // same gate calendar even if it never trades. The seed is not an
        // input to the decision rule.
        let mut gate = ChaCha8Rng::seed_from_u64(job.seed ^ 0x73ad_e51f_b6c8_9073);
        Some(Self {
            policy: Policy {
                style,
                ..Default::default()
            },
            tape: Tape::new(unit, last),
            until: gate.gen_range(142..262),
            gate,
            rejected: 0,
            forced: false,
            rounds: 0,
            wins: 0,
            flat_net: 0.,
        })
    }

    // Offline experiment fork. No calendar or injected decisions. Both
    // branches re-evaluate stops and possible exits at their next gate.
    pub(super) fn comparison(&self, position: i64) -> Option<(Self, f64)> {
        if self.until != 0 || self.policy.stage != Stage::Build || self.forced {
            return None;
        }
        let held = position.abs();
        let treatment = match self.policy.style {
            Style::Wait if held >= BASE / 2 && (held >= BASE || self.policy.left == 0) => {
                Style::Push
            }
            Style::Ambush if held >= 12 => Style::Nudge,
            _ => return None,
        };
        let mut other = self.clone();
        other.policy.style = treatment;
        Some((other, self.flat_net))
    }

    pub(super) fn status(&self) -> Value {
        json!({"stage":self.policy.stage, "rounds":self.rounds, "wins":self.wins,
              "closed_net":self.flat_net, "rejected":self.rejected, "margin_call":self.forced})
    }
}

// All operations go through the exact same queue, fees, margin checks, and
// FIFO settlement as the manual desk. The engine alone knows the time limit.
pub(super) struct Auto<'a> {
    pub(super) player: &'a mut Player,
    pub(super) bot: &'a mut Operator,
    pub(super) job: Job,
    pub(super) end: usize,
}

impl Auto<'_> {
    fn execute(&mut self, w: &mut World, step: usize, action: Action) -> Result<()> {
        let p = &mut self.player;
        if action == Action::Keep {
            return Ok(());
        }
        if let Some(o) = p.open() {
            if let Action::Order {
                signed,
                limit,
                rest: true,
                tag,
            } = action
            {
                if o.limit == limit
                    && o.signed.signum() * (o.signed.abs() - o.filled) == signed
                    && o.tag == Some(tag)
                {
                    return Ok(());
                }
            }
            p.cancel(w, step, Status::Canceled)?;
        }
        if let Action::Order {
            signed,
            limit,
            rest,
            tag,
        } = action
        {
            ensure!(
                (p.position + signed).abs() <= MAX_POSITION,
                "operator risk budget exceeded"
            );
            if p.place(w, self.job, step, signed, limit, rest).is_err() {
                self.bot.rejected += 1;
            } else {
                p.orders.last_mut().unwrap().tag = Some(tag);
            }
        }
        Ok(())
    }
}

impl Participant for Auto<'_> {
    fn prepare(&mut self, w: &mut World, step: usize) -> Result<()> {
        let bot = &mut self.bot;
        if bot.until > 0 {
            bot.until -= 1;
            return Ok(());
        }
        bot.until = bot.gate.gen_range(1..=5);
        let lag = bot.gate.gen_range(1..=7);
        let coin = bot.gate.gen();
        let pos = self.player.position;
        let snapshot = Screen {
            signal: bot.tape.read(lag),
            bid: w.book.best(Buy).unwrap_or(0),
            ask: w.book.best(Sell).unwrap_or(0),
            position: pos,
            average: self.player.average,
        };
        if pos != 0 && self.job.capital as f64 + self.player.net(w) < Player::margin(w) as f64 {
            bot.forced = true;
        }
        let action = if bot.forced || step + 240 >= self.end {
            bot.policy.stage = Stage::Exit;
            if pos == 0 {
                Action::Cancel
            } else {
                sweep(
                    snapshot,
                    -pos,
                    8,
                    if bot.forced { "margin" } else { "finish" },
                )
            }
        } else {
            bot.policy.decide(snapshot, coin)
        };
        self.execute(w, step, action)
    }

    fn submit(&mut self, w: &mut World, minute: usize, half: usize) {
        self.player.submit(w, minute, half);
    }

    fn observe(&mut self, w: &World, step: usize) {
        let before = self.player.position;
        self.player.observe(w, step);
        let bot = &mut self.bot;
        bot.tape.push(w.book.last, &w.book.tape);
        if before != 0 && self.player.position == 0 {
            let net = self.player.net(w);
            bot.rounds += 1;
            bot.wins += usize::from(net > bot.flat_net);
            bot.flat_net = net;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::super::super::tests::job;
    use super::*;

    fn book(sign: i64) -> Screen {
        Screen {
            signal: Signal {
                last: 1000,
                unit: 4,
                fast: 4 * sign,
                swing: 6 * sign,
                drift: 8 * sign,
                activity: 1.4,
                imbalance: 0.,
            },
            bid: 999,
            ask: 1001,
            position: 0,
            average: 0.,
        }
    }

    #[test]
    fn patient_limits_hold_price_and_only_test_real_inventory() {
        for sign in [-1, 1] {
            for style in [Style::Ambush, Style::Nudge] {
                let mut p = Policy {
                    style,
                    ..Default::default()
                };
                let mut b = book(sign);
                let order = p.decide(b, 0);
                assert_eq!(
                    order,
                    Action::Order {
                        signed: -sign * 36,
                        limit: 1000 + sign * 7,
                        rest: true,
                        tag: "reserve"
                    }
                );
                b.bid += sign * 3;
                b.ask += sign * 3;
                assert_eq!(p.decide(b, 0), order);
                b.position = -sign * 12;
                b.average = (1000 + sign * 7) as f64;
                let expected = if style == Style::Ambush {
                    Action::Cancel
                } else {
                    sweep(b, -sign * 3, 1, "nudge")
                };
                assert_eq!(p.decide(b, 0), expected);
                assert_eq!(p.decide(b, 0), expected);
                assert!(
                    matches!(p.decide(b,0),Action::Order{signed,tag:"offer",..} if signed == -b.position)
                );
            }
        }
    }

    #[test]
    fn either_side_can_use_each_wait_in_the_best_price_control() {
        for low in 0..4 {
            for high in [0, 1] {
                let mut p = Policy {
                    style: Style::Random,
                    ..Default::default()
                };
                let side = if high == 0 { -1 } else { 1 };
                assert_eq!(
                    p.decide(book(1), low | high << 31),
                    Action::Order {
                        signed: 36 * side,
                        limit: 1000 - side,
                        rest: true,
                        tag: "build"
                    }
                );
                assert_eq!(p.left, 3 + low as u16);
            }
        }
    }

    #[test]
    fn random_reserve_reuses_the_trigger_distance_and_no_push() {
        for dir in [-1, 1] {
            for draw in [0u32, 1u32 << 31] {
                let mut p = Policy {
                    style: Style::FarRandom,
                    ..Default::default()
                };
                let mut b = book(dir);
                let side = if draw == 0 { -1 } else { 1 };
                b.signal.fast = 0;
                assert_eq!(p.decide(b, draw), Action::Keep);
                b = book(dir);
                assert_eq!(
                    p.decide(b, draw),
                    Action::Order {
                        signed: 36 * side,
                        limit: 1000 - 7 * side,
                        rest: true,
                        tag: "reserve"
                    }
                );
                b.position = side * 18;
                b.average = (1000 - 7 * side) as f64;
                assert_eq!(p.decide(b, draw), Action::Cancel);
                assert_eq!(p.decide(b, draw), Action::Cancel);
            }
        }
    }

    #[test]
    fn no_fill_means_no_push_and_no_assumed_exit() {
        for style in [Style::Push, Style::Nudge] {
            let mut p = Policy {
                style,
                ..Default::default()
            };
            for n in 0..60 {
                if let Action::Order { tag, .. } = p.decide(book(1), n) {
                    assert!(matches!(tag, "build" | "reserve"));
                }
            }
        }
    }

    #[test]
    fn driver_is_irregular_and_unrelated_to_strategy_decisions() -> Result<()> {
        let mut job = job();
        job.capital = 1_000_000;
        let mut p = Player::default();
        let mut q = Player::default();
        let mut w = World::new(23);
        let mut a = Operator::new(Style::Push, job, 4., START).unwrap();
        let mut b = Operator::new(Style::Ambush, job, 4., START).unwrap();
        let mut phases = [0; 6];
        for k in 0..END {
            if a.until == 0 {
                phases[(k % 120) / 20] += 1;
            }
            Auto {
                player: &mut p,
                bot: &mut a,
                job,
                end: END,
            }
            .prepare(&mut w, k)?;
            Auto {
                player: &mut q,
                bot: &mut b,
                job,
                end: END,
            }
            .prepare(&mut w, k)?;
            assert_eq!(a.until, b.until);
        }
        assert!(phases.iter().all(|n| (2100..2700).contains(n)));
        assert!(p.orders.is_empty() && q.orders.is_empty());
        Ok(())
    }
}
