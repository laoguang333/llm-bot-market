//! Fixed public desks. Only the adapter owns the calendar and receives Start.
//! Register reviewed strategies below. Never pass the seed or settlement to them.
mod a1;
mod a10;
mod a2;
mod a3;
mod a4;
mod a5;
mod a6;
mod a7;
mod a8;
mod a9;

use super::{Clock, Recorder, Settings};
use bot_api::{Action, Bot, DividendPolicy, Observation, Start, Tick};
use std::sync::Arc;

pub struct Strategy {
    pub name: &'static str,
    create: fn() -> Box<dyn Public>,
}

trait Public: Send {
    fn decide(&mut self, obs: &Observation) -> Vec<Action>;
}

struct Hold;
impl Public for Hold {
    fn decide(&mut self, _: &Observation) -> Vec<Action> {
        Vec::new()
    }
}

pub static REGISTRY: &[Strategy] = &[
    Strategy {
        name: "a1",
        create: || Box::new(a1::Rider::default()),
    },
    Strategy {
        name: "a2",
        create: || Box::new(a2::Pivot::default()),
    },
    Strategy {
        name: "a3",
        create: || Box::new(a3::Queue::default()),
    },
    Strategy {
        name: "a4",
        create: || Box::new(a4::Displacement::default()),
    },
    Strategy {
        name: "a5",
        create: || Box::new(a5::Reversal::default()),
    },
    Strategy {
        name: "a6",
        create: || Box::new(a6::Band::default()),
    },
    Strategy {
        name: "a7",
        create: || Box::new(a7::Basket::default()),
    },
    Strategy {
        name: "a8",
        create: || Box::new(a8::Dealer::default()),
    },
    Strategy {
        name: "a9",
        create: || Box::new(a9::Reader::default()),
    },
    Strategy {
        name: "a10",
        create: || Box::new(a10::Auction::default()),
    },
    Strategy {
        name: "hold",
        create: || Box::new(Hold),
    },
];

impl Strategy {
    pub fn seat(
        &'static self,
        start: &Start,
        settings: Settings,
        recorder: &Arc<Recorder>,
    ) -> Box<dyn Bot> {
        Box::new(Seat {
            name: self.name,
            clock: Clock::new(start, settings, false, Arc::clone(recorder)),
            strategy: (self.create)(),
        })
    }
}

struct Seat {
    name: &'static str,
    clock: Clock,
    strategy: Box<dyn Public>,
}

impl Bot for Seat {
    fn dividend_waiting(&mut self, tick: Tick) -> bool {
        self.clock.waiting(tick)
    }

    fn on_tick(&mut self, obs: &Observation) -> Vec<Action> {
        self.clock
            .enter(obs.tick)
            .expect("decision outside personal window");
        let actions = self.strategy.decide(obs);
        self.clock.record(obs.tick, !actions.is_empty(), false);
        actions
    }

    fn dividend_policy(&self) -> Option<DividendPolicy> {
        Some(DividendPolicy {
            style: self.name,
            source: "public",
            trading_only: true,
            ..Default::default()
        })
    }
}
