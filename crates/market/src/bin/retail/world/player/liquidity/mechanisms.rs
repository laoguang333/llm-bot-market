//! Minute-boundary ablations. An idle branch accompanies each change of
//! ordinary policy. Reference plans are recorded from the baseline idle fork.
use super::*;
use plans::background::Batch;

const SLOTS: [usize; 8] = [1, 10, 20, 40, 60, 120, 240, 720];

#[derive(Serialize, PartialEq, Eq, Debug)]
struct Observation {
    top: Top,
    qty: i64,
    decisions: usize,
    flow: Flow,
}

struct Experiment<'a> {
    start: usize,
    ticks: usize,
    player: Player,
    sign: i64,
    arm: Option<&'a Arm>,
    flow: Flow,
    points: Vec<Observation>,
    job: Job,
    error: Option<anyhow::Error>,
}

impl Experiment<'_> {
    // Queue at the end of the previous slot, never inspect the book after
    // the next background submission when setting a price.
    fn queue(&mut self, w: &World, t: usize) -> Result<()> {
        if let Some(a) = self.arm {
            let slots = a.duration.max(1);
            let k = t - self.start + 1;
            if k <= slots {
                let due = (a.qty * k as i64 + slots as i64 - 1) / slots as i64;
                let qty = self.sign * due - self.player.position;
                if qty != 0 {
                    if let Some(price) = opposite(w, self.sign) {
                        self.player.place(
                            w,
                            self.job,
                            t,
                            qty,
                            price + self.sign * a.slip,
                            false,
                        )?;
                    }
                }
            }
        }
        Ok(())
    }
}

impl Participant for Experiment<'_> {
    fn submit(&mut self, w: &mut World, minute: usize, half: usize) {
        self.player.submit(w, minute, half);
    }
    fn observe(&mut self, w: &World, step: usize) {
        self.player.observe(w, step);
        self.flow.read(w, self.job.retail);
        if SLOTS.get(self.points.len()) == Some(&(step + 1 - self.start)) {
            self.points.push(Observation {
                top: Top::read(w),
                qty: self.player.position.abs(),
                decisions: w.clock - self.ticks,
                flow: self.flow,
            });
        }
        if self.error.is_none() {
            self.error = self.queue(w, step + 1).err();
        }
    }
}

fn simulate(
    base: &Historical<'_>,
    start: usize,
    arm: Option<&Arm>,
    sign: i64,
    source: Stream<'_, Batch>,
) -> Result<Vec<Observation>> {
    let mut b = base.fork();
    let w = &b.s.w;
    let mut probe = Experiment {
        start,
        ticks: w.clock,
        player: player(b.job.retail, w),
        sign,
        arm,
        flow: Flow::default(),
        points: Vec::new(),
        job: b.job,
        error: None,
    };
    probe.queue(w, start)?;
    b.play(start / 120, 6, &mut probe, source)?;
    if let Some(e) = probe.error {
        return Err(e);
    }
    ensure!(probe.points.len() == SLOTS.len());
    if b.job.audit {
        b.s.w.audit();
        assert_eq!(probe.player.position, b.s.w.a[0].pos);
        assert_eq!(
            probe
                .player
                .fills
                .iter()
                .map(|e| e.price * e.signed)
                .sum::<i64>(),
            b.s.w.a[0].ledger
        );
    }
    Ok(probe.points)
}

pub(super) fn run(
    base: &Historical<'_>,
    at: &[usize],
    arms: &[Arm],
    path: &Path,
    components: bool,
) -> Result<()> {
    let mut out = BufWriter::new(fs::File::create(path)?);
    let mut live = Branch::new(base);
    let mut t = 0;
    let mut quiet = Chart::default();
    for &start in at {
        ensure!(start % 120 == 0 && start >= t && start + 720 <= END);
        live.drive(t, start, &mut quiet)?;
        t = start;
        ensure!(live.minute.is_none());
        let original = &live.market;
        // No changes to any order, signal or random state before this point.
        let mut tape = vec![];
        let control = simulate(original, start, None, 1, Stream::Save(&mut tape))?;
        if original.job.audit {
            for source in [Stream::Relative(&tape), Stream::Frozen(&tape)] {
                assert_eq!(control, simulate(original, start, None, 1, source)?);
            }
        }
        if components {
            // Use exactly the same pre-trade book and the same draws for
            // every treatment. No outstanding native plan crosses this point.
            ensure!(start.is_multiple_of(3600) && original.job.execution == Some(Rule::Tasks));
            for (name, flat, instant) in [
                ("base", false, false),
                ("layers", true, true),
                ("price_time", false, true),
                ("recovery", true, false),
                ("curve", false, false),
            ] {
                let mut b = original.fork();
                if name != "base" {
                    b.job.execution = Some(Rule::Curve);
                    b.bg.enable_curve(flat, instant);
                    b.bg.setup(&mut b.s.w);
                }
                let idle = simulate(&b, start, None, 1, Stream::Relative(&tape))?;
                if b.job.audit && name == "base" {
                    assert_eq!(control, idle);
                }
                for a in arms {
                    ensure!(!a.rest && !a.fixed && !a.urgent && a.wait == 0);
                    for sign in [1, -1] {
                        if opposite(&original.s.w, sign).is_none() {
                            continue;
                        }
                        let actual = simulate(&b, start, Some(a), sign, Stream::Relative(&tape))?;
                        let line = json!({"arm":a.name,"side":sign,"start":start,"mode":name,"slots":SLOTS,"idle":idle,"actual":actual});
                        serde_json::to_writer(&mut out, &line)?;
                        writeln!(out)?;
                    }
                }
            }
            continue;
        }
        let mut flat = original.fork();
        flat.job.activity_response = None;
        let mut latest = original.fork();
        latest.job.quote_floor = Some(100);
        let no_response = simulate(&flat, start, None, 1, Stream::Live)?;
        let all_live = simulate(&latest, start, None, 1, Stream::Live)?;
        for a in arms {
            ensure!(!a.rest && !a.fixed && a.wait == 0 && !a.urgent);
            for sign in [1, -1] {
                if opposite(&original.s.w, sign).is_none() {
                    continue;
                }
                for (name, b, source, idle) in [
                    ("base", original, Stream::Live, &control),
                    ("history", original, Stream::Relative(&tape), &control),
                    ("anchor", original, Stream::Frozen(&tape), &control),
                    ("flat", &flat, Stream::Live, &no_response),
                    ("live", &latest, Stream::Live, &all_live),
                ] {
                    let actual = simulate(b, start, Some(a), sign, source)?;
                    let line = json!({"arm":a.name,"side":sign,"start":start,"mode":name,"slots":SLOTS,"idle":idle,"actual":actual});
                    serde_json::to_writer(&mut out, &line)?;
                    writeln!(out)?;
                }
            }
        }
    }
    out.flush()?;
    Ok(())
}
