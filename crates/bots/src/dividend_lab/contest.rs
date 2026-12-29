//! Reviewed public-only entrants. Each participant owns its strategy state and
//! receives the same personal clock as the ordinary account it replaces.
use super::activity::{Clock, Recorder, Settings};
use bot_api::{Action, Bot, DividendPolicy, Observation, Start, Tick};
use std::sync::Arc;

pub const STYLES: [&str; 153] = [
    "carry", "rotation", "discount", "A1", "A2", "A3", "A4", "A5", "A6", "A7", "A8", "A9", "A10",
    "A11", "A12", "A13", "A14", "A15", "A16", "A17", "A18", "A19", "A20", "A21", "A22", "A23",
    "A24", "A25", "A26", "A27", "A28", "A29", "A30", "A31", "A32", "A33", "A34", "A35", "A36",
    "A37", "A38", "A39", "A40", "A41", "A42", "A43", "A44", "A45", "A46", "A47", "A48", "A49",
    "A50", "A51", "A52", "A53", "A54", "A55", "A56", "A57", "A58", "A59", "A60", "A61", "A62",
    "A63", "A64", "A65", "A66", "A67", "A68", "A69", "A70", "A71", "A72", "A73", "A74", "A75",
    "A76", "A77", "A78", "A79", "A80", "A81", "A82", "A83", "A84", "A85", "A86", "A87", "A88",
    "A89", "A90", "A91", "A92", "A93", "A94", "A95", "A96", "A97", "A98", "A99", "A100", "A101",
    "A102", "A103", "A104", "A105", "A106", "A107", "A108", "A109", "A110", "A111", "A112", "A113",
    "A114", "A115", "A116", "A117", "A118", "A119", "A120", "A121", "A122", "A123", "A124", "A125",
    "A126", "A127", "A128", "A129", "A130", "A131", "A132", "A133", "A134", "A135", "A136", "A137",
    "A138", "A139", "A140", "A141", "A142", "A143", "A144", "A145", "A146", "A147", "A148", "A149",
    "A150",
];
type Builder = fn(&Start) -> Box<dyn Bot>;
mod desk;
mod independent;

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
mod a2;
mod a20;
mod a3;
mod a4;
mod a5;
mod a6;
mod a7;
mod a8;
mod a9;

// An unregistered group must never silently inherit a legacy strategy.
const BUILDERS: [Option<Builder>; 20] = [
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
    match group {
        1..=20 => BUILDERS[group - 1].is_some(),
        21..=150 => group <= 20 + independent::POLICIES.len(),
        _ => false,
    }
}

pub fn participant(
    group: usize,
    start: &Start,
    timing: Settings,
    recorder: &Arc<Recorder>,
    calendar: Tick,
    trial: Option<i64>,
) -> Option<Box<dyn Bot>> {
    let clock = Clock::new(start, timing, false, Arc::clone(recorder));
    // A diagnostic prefix must not expose its stopping point to the strategy.
    let mut opening = start.clone();
    opening.rules.ticks_total = calendar;
    opening.seed = 0;
    let strategy = if group <= 20 {
        let build = BUILDERS.get(group.checked_sub(1)?)?.as_ref()?;
        build(&opening)
    } else {
        let &(decide, variant) = independent::POLICIES.get(group - 21)?;
        Box::new(desk::Desk::new(
            &opening,
            decide,
            trial.unwrap_or(variant),
            group >= 32,
        ))
    };
    Some(Box::new(Entrant {
        clock,
        strategy,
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
