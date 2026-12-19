//! Offline lab. Baselines are independent forks, never a price input to a
//! strategy. It shares the production desk's clock, roles and order path.
use super::*;
use operator::Style;
use std::io::Write;
mod alignment;
mod paired;
mod timing;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Study {
    job: Job,
    minutes: usize,
    operators: Vec<Style>,
    crowds: Vec<bool>,
    #[serde(default)]
    probes: Vec<usize>,
    #[serde(default)]
    probe_lots: Option<i64>,
    #[serde(default)]
    trace: bool,
    // Diagnostic only. Reproduce the original cost-basis handover artifact.
    #[serde(default)]
    handover: bool,
    #[serde(default)]
    alignment: bool,
    #[serde(default)]
    pairs: usize,
    #[serde(default)]
    anchor: Anchor,
}

#[derive(Default, Debug, Deserialize, Serialize, PartialEq, Eq, Clone, Copy)]
#[serde(rename_all = "snake_case")]
enum Anchor {
    #[default]
    Normal,
    Live,
    Close,
    Aligned,
    Shifted,
    Staggered,
}

impl Anchor {
    fn percent(self) -> Option<u32> {
        match self {
            Self::Live => Some(100),
            Self::Close => Some(0),
            _ => None,
        }
    }

    fn timing(self) -> Option<alignment::Mode> {
        use alignment::Mode;
        match self {
            Self::Aligned => Some(Mode::Aligned),
            Self::Shifted => Some(Mode::Shifted),
            Self::Staggered => Some(Mode::Staggered),
            _ => None,
        }
    }
}

#[derive(Default, Serialize)]
struct Execution {
    lots: i64,
    passive: i64,
    added: i64,
    max_position: i64,
    // Disjoint ten-second buckets. Opening orders / first fill / round-trip
    // net, assigned to the first fill of the round, including losing exits.
    build_orders: [usize; 6],
    entries: [usize; 6],
    pnl: [f64; 6],
    exit_trades: usize,
    win_trades: usize,
    best: f64,
    worst: f64,
}

impl Execution {
    fn measure(p: &Player, audit: bool) -> Result<Self> {
        let mut a = Self::default();
        let mut pos = 0i64;
        let mut phase = 0;
        let mut net = 0.;
        for order in &p.orders {
            if matches!(order.tag, Some("build" | "follow" | "reserve")) {
                a.build_orders[((order.at - 1) / 20) % 6] += 1;
            }
        }
        for f in &p.fills {
            let n = f.signed.abs();
            if pos == 0 {
                phase = ((f.at - 1) / 20) % 6;
                a.entries[phase] += 1;
            }
            if audit {
                ensure!(
                    pos * f.signed >= 0 || n <= pos.abs(),
                    "an exit reversed the operator"
                );
            }
            a.lots += n;
            a.passive += i64::from(f.passive) * n;
            a.added += i64::from(matches!(p.orders[f.id - 1].tag, Some("push" | "nudge"))) * n;
            net -= (f.signed * f.price) as f64 + 0.5 * n as f64;
            pos += f.signed;
            a.max_position = a.max_position.max(pos.abs());
            if pos == 0 {
                a.pnl[phase] += net;
                a.exit_trades += 1;
                a.win_trades += usize::from(net > 0.);
                a.best = a.best.max(net);
                a.worst = a.worst.min(net);
                net = 0.;
            }
        }
        Ok(a)
    }
}

fn session(
    base: &Historical<'_>,
    roles: Roles,
    end: usize,
    trace: bool,
    pairs: usize,
    anchor: Anchor,
    warm: &Chart,
) -> Result<Value> {
    let mut g = Game::new(base, roles);
    if let Some(pct) = anchor.percent() {
        timing::pin(&mut g.live, pct);
    }
    let mut reference = anchor.timing().map(|mode| {
        debug_assert!(warm.candles.len().is_multiple_of(24));
        alignment::Reference::from_completed(base, mode, &warm.candles)
    });
    let mut samples = vec![];
    let compare = pairs > 0 && matches!(roles.operator, Style::Wait | Style::Ambush);
    let mut next = 0;
    let mut bins = [[0i64; 7]; 6];
    let mut prev = [[0i64; 2]; 7];
    for at in (BAR..=end).step_by(BAR) {
        if compare && next < at && at + 240 < end {
            while g.step < at {
                if g.step >= next {
                    if let Some(pair) = paired::record(&g, end)? {
                        samples.push(pair);
                        // Take at most one opportunity per fixed part of
                        // the session. No condition on future fills or P&L.
                        next = ((g.step * pairs / end + 1) * end).div_ceil(pairs);
                        break;
                    }
                }
                g.drive_live(g.step + 1, end)?;
            }
        }
        if let Some(q) = &mut reference {
            g.drive_live_with(at, end, q)?;
        } else {
            g.drive_live(at, end)?;
        }
        if let Some(c) = &g.live.market.crowd {
            let now = c.counts();
            for j in 0..7 {
                bins[(at / BAR - 1) % 6][j] += (now[j][0] + now[j][1]) - (prev[j][0] + prev[j][1]);
            }
            prev = now;
        }
    }
    if base.job.audit {
        g.audit_account()?;
    }
    let w = &g.live.market.s.w;
    let p = &g.player;
    let trades = Execution::measure(p, base.job.audit)?;
    let net = p.net(w);
    if base.job.audit {
        ensure!(
            trades.lots == p.traded && (p.position != 0 || trades.pnl.iter().sum::<f64>() == net),
            "operator P&L mismatch"
        );
        if let Some(o) = &g.operator {
            ensure!(
                o.status()["rounds"] == trades.exit_trades
                    && o.status()["wins"] == trades.win_trades,
                "round count mismatch"
            );
        }
    }
    let market = &p.chart.candles;
    let mut volume = 0i64;
    let mut range = 0i64;
    let mut movement = 0i64;
    for m in market.as_chunks::<6>().0 {
        let high = m.iter().map(|b| b[1]).max().unwrap();
        let low = m.iter().map(|b| b[2]).min().unwrap();
        range += high - low;
        volume += m.iter().map(|b| b[4]).sum::<i64>();
        movement += (m[5][3] - m[0][0]).abs();
    }
    let mut row = json!({
        "roles":roles,"open":base.s.w.book.last, "last":w.book.last,
        "account":p.account(w,base.job),"status":g.operator.as_ref().map(Operator::status),
        "net_flat":(p.traded>0 && p.position==0).then_some(net),
        "execution":trades,"orders":p.orders.len(), "crowd_phase":bins,"pairs":samples,
        "market":{"volume":volume,"range":range,"movement":movement},
        "behavior":g.live.market.crowd.as_ref().map(|c| c.report(w))
    });
    if trace {
        row["trace"] = json!({"bars":market,"fills":p.fills,"orders":p.orders});
    }
    Ok(row)
}

pub(crate) fn run(root: &Path, code: &str, dir: &Path) -> Result<()> {
    let (m, activity) = load_models(root, code)?;
    let cases = Cases::load(dir, code)?;
    let mut out = io::BufWriter::new(io::stdout().lock());
    for line in io::stdin().lock().lines() {
        let Study {
            job,
            minutes,
            operators,
            crowds,
            probes,
            probe_lots,
            trace,
            handover,
            alignment,
            pairs,
            anchor,
        } = serde_json::from_str(&line?)?;
        let lots = probe_lots.unwrap_or(500);
        ensure!(
            (1..=500).contains(&lots)
                && job.retail >= N
                && job.warm == 4680
                && job.private
                && !job.paired
                && job.quote_floor.is_some()
                && job.live_quotes.is_some()
                && (5..=480).contains(&minutes)
                && (1..=2).contains(&crowds.len())
                && operators.len() <= 12
                && pairs <= 60
                && (anchor == Anchor::Normal || probes.is_empty())
                && (anchor.timing().is_none() || pairs == 0)
                && (!alignment
                    || (minutes == 480
                        && !handover
                        && operators.is_empty()
                        && probes.first().is_some_and(|&at| at >= 20 * 120)))
                && probes.windows(2).all(|t| t[0] < t[1])
                && probes.len() <= 192
                && probes
                    .iter()
                    .all(|&s| (1..=minutes * 120 - 240).contains(&s))
                && (!operators.is_empty() || !probes.is_empty()),
            "invalid behavioral study"
        );
        let mut rows = Vec::new();
        let mut effects = Vec::new();
        let mut natural = Vec::new();
        for crowd in crowds {
            let bg = Agents::historical(&cases, job)?;
            let mut warm = Chart::default();
            // The offline-only quote clock takes its first four minutes
            // of trailing prices from the actual preheat, no synthetic fill.
            let mut base = if anchor.timing().is_some() {
                Market::warm_accounts(&m, &activity, job, bg, &mut warm, crowd && !handover)?
            } else {
                Market::warm_accounts(
                    &m,
                    &activity,
                    job,
                    bg,
                    &mut Pilot::new(Strategy::Idle, job),
                    crowd && !handover,
                )?
            };
            if crowd && handover {
                base.attach_crowd();
            }
            for &operator in &operators {
                let roles = Roles { operator, crowd };
                rows.push(session(
                    &base,
                    roles,
                    minutes * 120,
                    trace,
                    pairs,
                    anchor,
                    &warm,
                )?);
            }
            if !probes.is_empty() {
                timing::run(
                    &base,
                    crowd,
                    &probes,
                    lots,
                    alignment,
                    &mut effects,
                    &mut natural,
                )?;
            }
        }
        let mut result = json!({"code":code,"job":job,"minutes":minutes,"anchor":anchor,"handover":handover,"rows":rows,"effects":effects});
        if !probes.is_empty() {
            result["probe_lots"] = json!(lots);
        }
        if alignment {
            result["natural"] = json!(natural);
        }
        serde_json::to_writer(&mut out, &result)?;
        writeln!(out)?;
        out.flush()?;
    }
    Ok(())
}
