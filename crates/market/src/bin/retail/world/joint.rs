//! Original joint neural stream used as an experimental control.
use super::*;

#[derive(Clone)]
pub(super) struct Joint<'a> {
    history: History,
    rng: ChaCha8Rng,
    law: &'a Law,
    job: Job,
    depth: i64,
    block: [[i32; 5]; 20],
    actor: usize,
}
// Keep both the original order and the inputs to the quoting rule. Freezing
// just the price would otherwise mechanically re-anchor the book every 500 ms.
#[derive(Clone, Copy)]
pub(super) struct Recorded {
    absolute: Intent,
    raw: [i32; 5],
    actor: usize,
    noise: [f32; 2],
}
impl Background for Joint<'_> {
    type Record = Recorded;
    const PER_MIN: usize = 120;
    fn setup(&self, w: &mut World) -> Inside {
        w.a.resize(w.population + EXTRA + 1, Account::default());
        Intent::seed(w, self.depth);
        self.history.inside
    }
    fn submit(
        &mut self,
        w: &mut World,
        row: &mut Row,
        step: usize,
        at: usize,
        source: &mut Stream<Recorded>,
    ) {
        let sub = step % 20;
        let wish = if let Stream::Frozen(tape) = source {
            tape[at].absolute
        } else {
            let (raw, actor, noise) = if let Stream::Relative(tape) = source {
                let r = tape[at];
                (r.raw, r.actor, r.noise)
            } else {
                if sub == 0 {
                    let q = self
                        .law
                        .sample(&self.history, self.job.short, self.rng.gen());
                    self.actor = q.actor;
                    self.block = *q.ticks;
                }
                (self.block[sub], self.actor, self.rng.gen())
            };
            let absolute = Intent::new(
                self.history.inside,
                raw,
                actor,
                self.job.background_bps as f32 / 10000.,
                self.law.improve(&self.history, noise[0]),
                noise[1],
            );
            if let Stream::Save(tape) = source {
                tape.push(Recorded {
                    absolute,
                    raw,
                    actor,
                    noise,
                });
            }
            absolute
        };
        row.requested += wish.active.abs();
        wish.apply(w, self.depth);
    }
    fn observe(
        &mut self,
        _: &mut World,
        _: &mut Row,
        step: usize,
        end: Inside,
        (volume, last): (i64, i64),
    ) -> Result<()> {
        self.history.observe(end, volume, last);
        if step % 20 == 19 {
            self.history.finish();
        }
        Ok(())
    }
}
impl<'a> Market<'a, Joint<'a>> {
    pub(super) fn new(m: &'a Model, act: &'a Activity, law: &'a Law, j: Job) -> Result<Self> {
        ensure!(
            !j.frontload && j.policy.is_none(),
            "plan options require independent plans"
        );
        let depth = (law.depth * j.background_bps as i64 / 10000).max(1);
        Self::build(
            m,
            act,
            j,
            Joint {
                history: History::new(Inside {
                    bid: START,
                    ask: START + 1,
                    last: START,
                    bq: depth,
                    aq: depth,
                }),
                rng: ChaCha8Rng::seed_from_u64(j.seed ^ 0xb772c61e6fc3854d),
                law,
                job: j,
                depth,
                block: [[0; 5]; 20],
                actor: 0,
            },
        )
    }
}
