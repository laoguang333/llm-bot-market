//! Reviewed public-only entrants. Each participant owns its strategy state and
//! receives the same personal clock as the ordinary account it replaces.
use super::activity::{Clock, Recorder, Settings};
use bot_api::{Action, Bot, DividendPolicy, Observation, Start, Tick};
use std::sync::Arc;

pub const STYLES: [&str; 23] = [
    "carry", "rotation", "discount", "A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9", "A10",
    "A11", "A12", "A13", "A14", "A15", "A16", "A17", "A18", "A19", "A20",
];
type Builder = fn(&Start) -> Box<dyn Bot>;

mod a1;
mod a10;
mod a11;
mod a12;
mod a13;
mod a14;
mod a15;
mod a16;
mod a17;
mod a18;
mod a19;
mod a20;
mod a2;
mod a3;
mod a4;
mod a5;
mod a6;
mod a7;
mod a8;
mod a9;

// An unregistered group must never silently inherit a legacy strategy.
const BUILDERS: [Option<Builder>; STYLES.len() - 3] = [
    Some(a1::build),
    Some(a2::build),
    Some(a3::build),
    Some(a4::build),
    Some(a5::build),
    Some(a6::build),
    Some(a7::build),
    Some(a8::build),
    Some(a9::build),
    Some(a10::build),
    Some(a11::build),
    Some(a12::build),
    Some(a13::build),
    Some(a14::build),
    Some(a15::build),
    Some(a16::build),
    Some(a17::build),
    Some(a18::build),
    Some(a19::build),
    Some(a20::build),
];

pub fn available(group: usize) -> bool {
    (1..=BUILDERS.len()).contains(&group) && BUILDERS[group - 1].is_some()
}

pub fn participant(
    group: usize,
    start: &Start,
    timing: Settings,
    recorder: &Arc<Recorder>,
    calendar: Tick,
) -> Option<Box<dyn Bot>> {
    let build = BUILDERS.get(group.checked_sub(1)?)?.as_ref()?;
    let clock = Clock::new(start, timing, false, Arc::clone(recorder));
    // A diagnostic prefix must not expose its stopping point to the strategy.
    let mut opening = start.clone();
    opening.rules.ticks_total = calendar;
    opening.seed = 0;
    Some(Box::new(Entrant {
        clock,
        strategy: build(&opening),
        style: STYLES[2 + group],
    }))
}

struct Entrant {
    clock: Clock,
    strategy: Box<dyn Bot>,
    style: &'static str,
}

impl Bot for Entrant {
    fn dividend_waiting(&mut self, tick: Tick) -> bool {
        self.clock.waiting(tick)
    }

    fn on_tick(&mut self, o: &Observation) -> Vec<Action> {
        if self.clock.enter(o.tick).is_none() {
            return Vec::new();
        }
        let actions = self.strategy.on_tick(o);
        self.clock.record(o.tick, !actions.is_empty(), false);
        actions
    }

    fn dividend_policy(&self) -> Option<DividendPolicy> {
        Some(DividendPolicy {
            style: self.style,
            opening_style: Some(self.style),
            source: "public",
            trading_only: true,
            ..Default::default()
        })
    }
}
