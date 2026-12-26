//! Named cloneable strategy states for counterfactuals only. The decision,
//! session clock, exchange constraints and end-of-game unwind are unchanged.
//! Forecast reporting is write-only, so no reporter is installed here.
use super::*;

#[derive(Clone)]
struct Live<D> {
    desk: D,
    decide: fn(&mut D, &Observation) -> Vec<Action>,
}

impl<D: Send + Clone + 'static> Strategy for Live<D> {
    fn plan(&mut self, o: &Observation) -> Vec<Action> {
        (self.decide)(&mut self.desk, o)
    }

    fn fork(&self) -> Option<Self> {
        Some(self.clone())
    }
}

pub fn branch_seat(
    name: &str,
    start: &Start,
    timing: Settings,
    seats: &Arc<Recorder>,
    calendar: Tick,
) -> Option<Box<dyn Bot>> {
    let Sessions { period, closed, .. } = timing.sessions?;
    macro_rules! seat {
        ($desk:ident) => {
            wrap(
                start,
                timing,
                seats,
                calendar,
                Live {
                    desk: $desk::Desk::new(start, period, closed),
                    decide: $desk::Desk::decide,
                },
            )
        };
    }
    match name {
        "fund_tide" => seat!(tide),
        "fund_north" => seat!(north),
        "fund_south" => seat!(south),
        _ => None,
    }
}
