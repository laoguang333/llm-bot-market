//! One half-second clock for players, pilots and all four backgrounds.
use super::*;

// Activity was fitted per 4,000 ordinary accounts in the original market.
// Here the observed tape includes the four cohorts as well. Convert only the
// activity model's *input* to whole-market units, preserving everyone else's
// history, the four native decisions and the half-second order calendar.
fn retail_rate(sim: &mut Simulation<'_>, job: Job) -> usize {
    if !job.retail_activity {
        return RATE * job.retail / N;
    }
    let history = &sim.w.history;
    let mut recent = history[history.len().saturating_sub(21)..].to_vec();
    let share = i64::from(10_000 - job.background_bps);
    for bar in &mut recent {
        bar.v = (bar.v * share + 5_000) / 10_000;
    }
    sim.calibrated_rate(&recent) * job.retail / N
}

// Optional activity experiment. Each *completed* ten seconds can change the
// number of ordinary customers arriving in the following ten seconds.
// The four historical cohorts still keep their own schedules.
pub(super) fn reaction_rate(
    base: usize,
    population: usize,
    power: u32,
    typical: f64,
    half: usize,
    range: i64,
) -> usize {
    let response = if half == 0 {
        1.
    } else {
        // Compare like amounts of elapsed time, with a one-tick floor.
        let normal = typical * (half as f64 / 120.).sqrt();
        ((range as f64 + 1.) / (normal + 1.)).powi(power as i32)
    };
    // A multiple of six gives exact 10s boundaries. The upper bound is
    // the reserved per-minute RNG block, the lower one permits staggered
    // maker decisions even in quiet periods.
    let min = 5 * population / N;
    let max = 4 * RATE * population / (6 * N);
    ((base as f64 * response / 6.).round() as usize).clamp(min, max) * 6
}

// Re-evaluate the reference of ordinary *limit* orders from public trades.
// One fixed account bucket per trader, no extra lottery or order. The switch
// never clamps trade prices or changes any of the four historical plans.
pub(super) fn live_fraction(lo: u32, hi: u32, unit: i64, open: i64, older: i64, last: i64) -> u32 {
    let drift = (2 * (last - open).abs()).max((last - older).abs());
    // In units of one-minute move, dividing the four-minute move by two.
    // Keep all live accounts to two units, then taper to lo by four units.
    let band = 4 * unit.max(1);
    let weight = (drift - band).clamp(0, band);
    hi - ((i64::from(hi - lo) * weight + band / 2) / band) as u32
}

// Offline clock interventions are separated from every participant. The
// normal market uses a zero-sized implementation, with no reference buffer,
// per-order flag, dynamic dispatch or additional clock in a live game.
pub(super) trait QuoteClock {
    fn observe(&mut self, _at: usize, _before: i64, _after: i64) {}
    fn reference(&self, _id: usize) -> Option<(i64, u32)> {
        None
    }
}
impl QuoteClock for () {}

// The order at j * 60_000 / rate belongs to [half * 500, (half + 1) * 500).
// Rounding down here can expire orders before an earlier decision is made.
pub(super) fn boundary(half: usize, rate: usize) -> usize {
    (half * rate).div_ceil(120)
}
// Both lab runs and the interactive desk advance the same market clock.
// A pause retains the rate, maker cursor and unfinished row. In particular it
// must not consume another random packet or regenerate any of the four plans.
#[derive(Clone)]
pub(super) struct Minute {
    minute: usize,
    offset: usize,
    pub(super) half: usize,
    base_rate: usize,
    rate: usize,
    response: Option<(u32, f64)>,
    previous_clock: usize,
    reference: Option<(u32, u32, i64, i64)>,
    group: usize,
    groups: usize,
    row: Row,
}

impl Minute {
    // An offline counterfactual can pin the ordinary limit-order reference
    // between two slots without touching earlier decisions or expiries.
    pub(super) fn pin_quotes(&mut self) {
        self.reference = None;
    }
}

impl Participant for Pilot {
    fn submit(&mut self, w: &mut World, minute: usize, half: usize) {
        if half.is_multiple_of(4) {
            self.act(w, minute, half / 4);
        }
    }
    fn finish(&mut self, w: &World) {
        Pilot::finish(self, w);
    }
}

impl<'a, B: Background> Market<'a, B> {
    pub(super) fn build(m: &'a Model, act: &'a Activity, j: Job, bg: B) -> Result<Self> {
        Self::warm(m, act, j, bg, &mut Pilot::new(Strategy::Idle, j))
    }
    pub(super) fn warm(
        m: &'a Model,
        act: &'a Activity,
        j: Job,
        bg: B,
        participant: &mut impl Participant,
    ) -> Result<Self> {
        Self::warm_accounts(m, act, j, bg, participant, false)
    }

    pub(super) fn warm_accounts(
        m: &'a Model,
        act: &'a Activity,
        j: Job,
        bg: B,
        participant: &mut impl Participant,
        crowd: bool,
    ) -> Result<Self> {
        let mut s = Simulation::new(m, act, j.config()?, &[]);
        let top = bg.setup(&mut s.w);
        let mut sim = Self {
            s,
            bg,
            job: j,
            top,
            crowd: None,
        };
        if crowd {
            sim.attach_crowd();
        }
        // Warming still processes every event and audit. No caller consumes
        // the several thousand research rows generated before time zero.
        sim.minutes(0, j.warm, participant, Stream::Live, |_| {})?;
        if let Some(crowd) = &mut sim.crowd {
            crowd.begin_session(&sim.s.w);
        }
        Ok(sim)
    }
    pub(super) fn attach_crowd(&mut self) {
        self.crowd = Some(Box::new(behavior::Crowd::new(
            &self.s.w,
            self.job.retail,
            self.s.unit(),
            self.job.audit,
        )));
    }
    pub(super) fn fork(&self) -> Self {
        Self {
            s: self.s.branch(),
            bg: self.bg.clone(),
            job: self.job,
            top: self.top,
            crowd: self.crowd.clone(),
        }
    }
    pub(super) fn play(
        &mut self,
        start: usize,
        minutes: usize,
        pilot: &mut impl Participant,
        source: Stream<B::Record>,
    ) -> Result<Vec<Row>> {
        let mut rows = Vec::with_capacity(minutes);
        self.minutes(start, minutes, pilot, source, |r| rows.push(r))?;
        Ok(rows)
    }

    fn minutes(
        &mut self,
        start: usize,
        minutes: usize,
        pilot: &mut impl Participant,
        mut source: Stream<B::Record>,
        mut emit: impl FnMut(Row),
    ) -> Result<()> {
        if let Stream::Frozen(tape) | Stream::Relative(tape) = &source {
            ensure!(
                tape.len() == minutes * B::PER_MIN,
                "incomplete reference stream"
            );
        }
        for minute in start..start + minutes {
            let mut state = self.begin_minute(minute, (minute - start) * 120);
            self.advance(&mut state, 120, pilot, &mut source, &mut ())?;
            emit(self.close_minute(state)?);
        }
        pilot.finish(&self.s.w);
        Ok(())
    }

    pub(super) fn begin_minute(&mut self, minute: usize, offset: usize) -> Minute {
        let s = &mut self.s;
        let t = s.elapsed;
        let base_rate = retail_rate(s, self.job);
        let rate = base_rate;
        let response = self.job.activity_response.map(|power| {
            let n = s.w.history.len().min(20);
            let typical = if n == 0 {
                f64::from(s.unit())
            } else {
                s.w.history
                    .iter()
                    .rev()
                    .take(n)
                    .map(|b| b.h - b.l)
                    .sum::<i64>() as f64
                    / n as f64
            };
            (power, typical.max(1.))
        });
        let previous_clock = s.w.clock;
        if rate > 0 {
            s.w.rng
                .set_word_pos((t * RATE * 4 * 6 * self.job.retail / N) as u128);
            s.prepare_signals();
        }
        s.w.bar = Bar::new(s.w.book.last);
        let row = Row {
            retail_decisions: if response.is_some() {
                Some(0)
            } else {
                self.job.retail_activity.then_some(rate)
            },
            ..Default::default()
        };
        let reference = self
            .job
            .quote_floor
            .zip(self.job.live_quotes)
            .filter(|_| !self.job.old_pair())
            .map(|(lo, hi)| {
                let older = s.w.history.iter().rev().nth(3).map_or(s.w.bar.o, |b| b.c);
                (lo, hi, s.unit().round() as i64, older)
            });
        let groups = s.maker_groups();
        Minute {
            minute,
            offset,
            half: 0,
            base_rate,
            rate,
            response,
            previous_clock,
            reference,
            group: 0,
            groups,
            row,
        }
    }

    pub(super) fn advance(
        &mut self,
        state: &mut Minute,
        end_half: usize,
        pilot: &mut impl Participant,
        source: &mut Stream<B::Record>,
        quotes: &mut impl QuoteClock,
    ) -> Result<()> {
        debug_assert!(state.half < end_half && end_half <= 120);
        let s = &mut self.s;
        let t = s.elapsed;
        let (mut group, groups, mut rate) = (state.group, state.groups, state.rate);
        let row = &mut state.row;
        for half in state.half..end_half {
            let step = t * 120 + half;
            let at = state.offset + half;
            let before = s.w.book.last;
            pilot.prepare(&mut s.w, state.minute * 120 + half)?;
            let vol = s.w.bar.v;
            if let Some((power, typical)) = state.response {
                if half % 20 == 0 {
                    rate = reaction_rate(
                        state.base_rate,
                        self.job.retail,
                        power,
                        typical,
                        half,
                        s.w.bar.h - s.w.bar.l,
                    );
                    *row.retail_decisions.as_mut().unwrap() += rate / 6;
                }
            }
            if rate > 0 {
                s.expire::<false>(t * 60000 + half * 500);
            } else {
                s.w.clock += 1;
            }
            self.bg.submit(&mut s.w, row, step, at, source);
            if half % 4 == 0 {
                group = 0;
            }
            pilot.submit(&mut s.w, state.minute, half);
            quotes.observe(state.minute * 120 + half, before, s.w.book.last);
            if let Some((lo, hi, unit, older)) = state.reference {
                s.set_live_fraction(live_fraction(lo, hi, unit, s.w.bar.o, older, s.w.book.last));
            }
            // Same count and staggered opportunity offsets as two-lines.
            let base = boundary(half / 4 * 4, rate);
            let span = boundary(half / 4 * 4 + 4, rate) - base;
            for j in boundary(half, rate)..boundary(half + 1, rate) {
                let now = t * 60000 + j * 60000 / rate;
                s.expire::<false>(now);
                if let Some(crowd) = &mut self.crowd {
                    s.decide_with::<false>(
                        now,
                        |w, id, draw| crowd.decide(w, id, draw),
                        |id| quotes.reference(id),
                    );
                } else {
                    s.decide_with::<false>(now, |_, _, _| None, |id| quotes.reference(id));
                }
                // Several maker groups can share a slot on a quiet tape.
                while group < groups && j == base + (2 * group + 1) * span / (2 * groups) {
                    s.quote_group(group);
                    group += 1;
                }
            }
            if self.job.audit && half % 4 == 3 {
                ensure!(group == groups, "skipped liquidity group");
            }
            let w = &mut s.w;
            let mut last = 0;
            for e in &w.book.tape {
                let id = e.taker as usize;
                let maker = e.maker as usize;
                let other = if maker <= self.job.retail {
                    0
                } else if maker <= w.population {
                    1
                } else {
                    2
                };
                let idx = if id == 0 {
                    6
                } else if id <= self.job.retail {
                    4
                } else if id <= w.population {
                    5
                } else {
                    id - w.population - 1
                };
                row.flow[idx] += e.qty;
                if id == 0 {
                    row.counterpart[other] += e.qty;
                }
                row.scalper_sides += e.qty * (i64::from(idx == 5) + i64::from(other == 1));
                last = if e.aggressor == Buy { 1 } else { -1 };
            }
            let end = Inside::read(w, self.top);
            self.top = end;
            if end.aq > 0 && end.bq > 0 {
                row.quotes += 1;
                row.depth += end.bq + end.aq;
                row.spread += end.ask - end.bid;
                if half == 119 {
                    row.mid2 = Some(end.mid2());
                }
            }
            self.bg.observe(w, row, step, end, (w.bar.v - vol, last))?;
            if let Some(crowd) = &mut self.crowd {
                crowd.observe(w);
            }
            pilot.observe(w, state.minute * 120 + half);
            w.book.tape.clear();
        }
        state.half = end_half;
        state.group = group;
        state.rate = rate;
        Ok(())
    }

    pub(super) fn close_minute(&mut self, state: Minute) -> Result<Row> {
        debug_assert_eq!(state.half, 120);
        let Minute {
            mut row,
            rate,
            previous_clock,
            ..
        } = state;
        let s = &mut self.s;
        let w = &mut s.w;
        let mut b = std::mem::take(&mut w.bar);
        row.bar = [b.o, b.h, b.l, b.c, b.v];
        row.whale = b.whale;
        row.forced = b.forced;
        for a in &w.a[s.config.population + 1..=w.population] {
            row.scalper_pos += a.pos;
            row.scalper_gross += a.pos.abs();
            row.scalper_mark += a.pos * b.c - a.ledger;
        }
        for (idx, a) in w.a[w.population + 1..].iter().enumerate() {
            row.background_pos[usize::from(idx >= 4)] += a.pos;
        }
        if self.job.audit {
            w.audit();
            if let Some(crowd) = &self.crowd {
                crowd.audit(w)?;
            }
            let ordinary: i64 = w.a[1..=s.config.population].iter().map(|a| a.pos).sum();
            ensure!(
                ordinary + row.scalper_pos + row.background_pos.iter().sum::<i64>() + w.a[0].pos
                    == 0
                    && row.counterpart.iter().sum::<i64>() == row.flow[6],
                "bad participant accounting"
            );
            ensure!(
                b.v == row.flow.iter().sum::<i64>() && b.l > 0 && b.h >= b.c && b.l <= b.c,
                "bad bar or volume accounting"
            );
            ensure!(
                w.clock - previous_clock
                    == row
                        .retail_decisions
                        .unwrap_or(if rate == 0 { 120 } else { rate }),
                "unexpected decision count"
            );
        }
        b.v = (b.v * N as i64 + s.config.population as i64 / 2) / s.config.population as i64;
        w.history.push(b);
        s.elapsed += 1;
        Ok(row)
    }
}
