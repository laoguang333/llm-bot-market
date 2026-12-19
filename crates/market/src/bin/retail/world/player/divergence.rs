//! Explicitly requested, test-only study. No player orders, no new prices,
//! no future case data. Fork indices are specified in completed 10 s bars.
use super::*;
use behavior::{Block, Probe, Review};
use std::io::{BufWriter, Write};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Study {
    root: String,
    out: String,
    code: String,
    games: Vec<GameSpec>,
}

#[derive(Deserialize)]
struct GameSpec {
    job: Job,
    trials: Vec<Trial>,
    reviews: Vec<usize>,
}

#[derive(Deserialize, Serialize)]
struct Trial {
    at: usize,
    block: Block,
    duration: usize,
    follow: usize,
}

#[derive(Default, Serialize, PartialEq, Eq, Debug)]
struct Sample {
    bar: [i64; 5],
    quote: [i64; 4],
    // Net aggressive contracts: other ordinary, makers, background, crowd.
    net: [i64; 4],
    filled: [[i64; 2]; 7],
    demand: [i64; 6],
}

struct Reader {
    retail: usize,
    row: Sample,
}

impl Participant for Reader {
    fn observe(&mut self, w: &World, _: usize) {
        let x = &mut self.row.bar;
        for e in &w.book.tape {
            x[1] = x[1].max(e.price);
            x[2] = x[2].min(e.price);
            x[3] = e.price;
            x[4] += e.qty;
            let id = e.taker as usize;
            let group = usize::from(id > self.retail) + usize::from(id > w.population);
            self.row.net[group] += if e.aggressor == Buy { e.qty } else { -e.qty };
        }
    }
}

#[derive(Default, Serialize)]
struct Trace {
    rows: Vec<Sample>,
    exits: Vec<[usize; 4]>,
    withheld: i64,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    reviews: Vec<Review>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    stops: Vec<[usize; 3]>,
}

impl Trace {
    fn advance(&mut self, game: &mut Branch<'_>, i: usize, block: Block) -> Result<()> {
        let m = &mut game.market;
        let crowd = m.crowd.as_mut().unwrap();
        let before = crowd.counts();
        let probe = crowd.probe.as_mut().unwrap();
        probe.bar = i;
        probe.block = block;
        let p = m.s.w.book.last;
        let mut reader = Reader {
            retail: m.job.retail,
            row: Sample {
                bar: [p, p, p, p, 0],
                ..Default::default()
            },
        };
        game.drive(i * BAR, (i + 1) * BAR, &mut reader)?;
        let mut row = reader.row;
        let m = &mut game.market;
        let book = &m.s.w.book;
        let (bid, bq, _) = book.price_levels(Buy).next_back().unwrap_or_default();
        let (ask, aq, _) = book.price_levels(Sell).next().unwrap_or_default();
        row.quote = [bid, ask, bq, aq];
        let crowd = m.crowd.as_mut().unwrap();
        row.filled = crowd.counts();
        for (pair, old) in row.filled.iter_mut().zip(before) {
            pair[0] -= old[0];
            pair[1] -= old[1];
        }
        // Passive fills are the seventh row and are already counted on
        // the active counterparty's side.
        row.net[3] = row.filled[..6].iter().map(|x| x[0] - x[1]).sum();
        row.net[0] -= row.net[3];
        let probe = crowd.probe.as_mut().unwrap();
        row.demand = std::mem::take(&mut probe.demand);
        self.exits.append(&mut probe.exits);
        self.withheld += std::mem::take(&mut probe.withheld);
        if m.job.audit {
            ensure!(row.bar[3] == book.last && m.s.w.a[0].pos == 0);
            ensure!(row.filled[0][0] <= row.demand[4] && row.filled[0][1] <= row.demand[5]);
            ensure!(row.demand[..4].windows(2).all(|x| x[0] >= x[1]));
            ensure!(row.net.iter().map(|x| x.abs()).sum::<i64>() <= row.bar[4]);
        }
        self.rows.push(row);
        Ok(())
    }
}

fn sample(
    base: &Historical<'_>,
    trials: Vec<Trial>,
    reviews: Vec<usize>,
    path: &Path,
) -> Result<()> {
    let mut live = Branch::new(base);
    let mut probe = Probe::new(base.job.retail);
    let mut schedule = Vec::new();
    if !reviews.is_empty() {
        ensure!(trials.iter().all(|t| t.block == Block::None));
        probe.checks = vec![[0; 2]; base.job.retail + 1];
        for at in reviews {
            ensure!(at >= 6 && at + 30 <= END / BAR);
            for age in [0, 1, 3, 6, 18, 30] {
                schedule.push((at + age, at));
            }
        }
    }
    let mut schedule = schedule.into_iter().peekable();
    live.market.crowd.as_mut().unwrap().probe = Some(probe);
    let mut idle = Trace::default();
    let mut branches = Vec::new();
    let mut trials = trials.into_iter().peekable();
    for i in 0..END / BAR {
        while trials.peek().is_some_and(|x| x.at == i) {
            let t = trials.next().unwrap();
            ensure!(i >= 6 && t.duration <= t.follow && i + t.follow <= END / BAR);
            let mut game = live.fork();
            game.market
                .crowd
                .as_mut()
                .unwrap()
                .probe
                .as_mut()
                .unwrap()
                .start = i;
            let mut trace = Trace::default();
            for j in 0..t.follow {
                let gate = if j < t.duration { t.block } else { Block::None };
                trace.advance(&mut game, i + j, gate)?;
            }
            branches.push((t, trace));
        }
        idle.advance(&mut live, i, Block::None)?;
        while schedule.peek().is_some_and(|&(end, _)| end == i + 1) {
            let (end, at) = schedule.next().unwrap();
            let m = &live.market;
            let crowd = m.crowd.as_ref().unwrap();
            idle.reviews.push(crowd.review(&m.s.w, at, end - at));
        }
    }
    ensure!(
        schedule.next().is_none(),
        "overlapping or unordered reviews"
    );
    let crowd = live.market.crowd.as_mut().unwrap();
    idle.stops = std::mem::take(&mut crowd.probe.as_mut().unwrap().stops);
    ensure!(
        trials.next().is_none(),
        "trials out of order or beyond close"
    );
    if base.job.audit {
        // The normal player chart has neither the probe nor intraminute pauses.
        let mut unmodified = Branch::new(base);
        let mut chart = Chart::default();
        unmodified.drive(0, END, &mut chart)?;
        ensure!(idle.rows.iter().map(|s| s.bar).eq(chart.candles));
        ensure!(
            unmodified.market.crowd.as_ref().unwrap().counts()
                == live.market.crowd.as_ref().unwrap().counts()
        );
        for (t, trace) in &branches {
            if trace.withheld == 0 {
                ensure!(
                    trace.rows == idle.rows[t.at..t.at + t.follow],
                    "unaltered fork changed"
                );
            }
        }
    }
    let mut out = BufWriter::new(fs::File::create(path)?);
    serde_json::to_writer(&mut out, &(base.job, base.s.unit(), idle, branches))?;
    out.flush()?;
    Ok(())
}

#[test]
#[ignore = "requires the local archive; python -B -m tools.trading_world.divergence"]
fn study() -> Result<()> {
    let study: Study = serde_json::from_slice(&fs::read(std::env::var("DIVERGENCE_JOB")?)?)?;
    let root = Path::new(&study.root);
    let (m, activity) = load_models(&root.join("models"), &study.code)?;
    let cases = Cases::load(&root.join("runs/retail-cohorts/book"), &study.code)?;
    for GameSpec {
        job,
        trials,
        reviews,
    } in study.games
    {
        let bg = Agents::historical(&cases, job)?;
        let base = Market::warm_accounts(
            &m,
            &activity,
            job,
            bg,
            &mut Pilot::new(Strategy::Idle, job),
            true,
        )?;
        let path = Path::new(&study.out).join(format!("{}-{}.json", study.code, job.seed));
        sample(&base, trials, reviews, &path)?;
    }
    Ok(())
}
