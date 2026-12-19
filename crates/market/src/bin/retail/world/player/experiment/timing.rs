//! Deliberately clocked *test instrument*, never selectable by a player
//! policy. Natural, all-live and all-previous-close start at the exact
//! same book for each time, with a matching idle fork under each anchor.
use super::*;

#[derive(Serialize, PartialEq)]
struct Path {
    side: i64,
    entered: i64,
    value: i64,
    price10: i64,
    price60: i64,
    mid60: Option<f64>,
    flow: [[i64; 2]; 7],
    marked: f64,
    residual: i64,
    net_flat: Option<f64>,
}

pub(super) fn pin(m: &mut Branch<'_>, pct: u32) {
    m.market.job.quote_floor = None;
    m.market.s.set_live_fraction(pct);
    if let Some(minute) = &mut m.minute {
        minute.pin_quotes();
    }
}

fn mid(w: &World) -> Option<f64> {
    Some((w.book.best(Buy)? + w.book.best(Sell)?) as f64 / 2.)
}

pub(super) fn counts(b: &Branch<'_>) -> [[i64; 2]; 7] {
    b.market.crowd.as_ref().map_or([[0; 2]; 7], |c| c.counts())
}

fn issue(b: &Branch<'_>, p: &mut Player, step: usize, signed: i64) -> Result<()> {
    let w = &b.market.s.w;
    if signed != 0 {
        if let Some(px) = w.book.best(if signed > 0 { Sell } else { Buy }) {
            p.place(
                w,
                b.market.job,
                step,
                signed,
                (px + 5 * signed.signum()).max(1),
                false,
            )?;
        }
    }
    Ok(())
}

fn path(
    b: &Branch<'_>,
    at: usize,
    side: i64,
    lots: i64,
    live: Option<u32>,
    mut clock: impl clock::QuoteClock,
) -> Result<Path> {
    let mut m = b.fork();
    if let Some(pct) = live {
        pin(&mut m, pct);
    }
    let last = m.market.s.w.book.last;
    let mut p = Player {
        retail: m.market.job.retail,
        chart: Chart {
            candles: vec![[last, last, last, last, 0]],
        },
        ..Default::default()
    };
    let prior = counts(&m);
    // Pace the order over ten seconds, retrying shortfalls. No bot has
    // access to this schedule or the other paths.
    for k in 0..20 {
        let signed = side * (lots * (k as i64 + 1) / 20) - p.position;
        issue(&m, &mut p, at + k, signed)?;
        m.drive_priced(at + k, at + k + 1, &mut p, &mut clock)?;
    }
    let price10 = m.market.s.w.book.last;
    let entered = p.position.abs();
    let value = m.market.s.w.a[0].ledger.abs();
    m.drive_priced(at + 20, at + 120, &mut p, &mut clock)?;
    let w = &m.market.s.w;
    let price60 = w.book.last;
    let mid60 = mid(w);
    let marked = p.net(w);
    let post = counts(&m);
    let flow = std::array::from_fn(|i| std::array::from_fn(|j| post[i][j] - prior[i][j]));
    for k in 120..240 {
        if p.position == 0 {
            break;
        }
        let signed = -p.position;
        issue(&m, &mut p, at + k, signed)?;
        m.drive_priced(at + k, at + k + 1, &mut p, &mut clock)?;
    }
    let w = &m.market.s.w;
    if m.market.job.audit {
        w.audit();
        ensure!(
            w.a[0].pos == p.position
                && w.a[0].ledger == p.fills.iter().map(|f| f.signed * f.price).sum::<i64>()
                && p.traded == 2 * entered - p.position.abs(),
            "stress-test settlement mismatch"
        );
    }
    Ok(Path {
        side,
        entered,
        value,
        price10,
        price60,
        mid60,
        flow,
        marked,
        residual: p.position,
        net_flat: (entered > 0 && p.position == 0).then_some(p.net(w)),
    })
}

pub(super) fn run(
    base: &Historical<'_>,
    crowd: bool,
    at: &[usize],
    lots: i64,
    alignment: bool,
    out: &mut Vec<Value>,
    natural: &mut Vec<Value>,
) -> Result<()> {
    let mut g = Game::new(
        base,
        Roles {
            crowd,
            operator: Style::Manual,
        },
    );
    if alignment {
        g.drive_live(20 * 120, END)?;
        for mode in alignment::MODES {
            natural.push(alignment::natural(&g, mode)?);
        }
    }
    let rules = if alignment {
        [Anchor::Aligned, Anchor::Shifted, Anchor::Staggered]
    } else {
        [Anchor::Normal, Anchor::Live, Anchor::Close]
    };
    for &t in at {
        g.drive_live(t, END)?;
        let w = &g.live.market.s.w;
        for name in rules {
            let fork = |side| -> Result<Path> {
                let Some(kind) = name.timing() else {
                    return path(&g.live, t, side, lots, name.percent(), ());
                };
                let r = alignment::Reference::from_game(&g, kind);
                let outcome = path(&g.live, t, side, lots, None, r)?;
                if base.job.audit && kind == alignment::Mode::Aligned {
                    ensure!(
                        outcome == path(&g.live, t, side, lots, None, ())?,
                        "rebuilt reference doesn't reproduce default"
                    );
                }
                Ok(outcome)
            };
            let idle = fork(0)?;
            for side in [1, -1] {
                let shock = fork(side)?;
                out.push(
                    json!({"at":t,"crowd":crowd,"quote":name,"start":w.book.last,
                           "mid":mid(w),"idle":idle,"shock":shock}),
                );
            }
        }
    }
    Ok(())
}
