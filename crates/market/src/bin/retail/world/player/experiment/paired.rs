//! Isolate additional orders after an identical, actually filled entry.
//! Each experiment stops at the first flat position. No subsequent round
//! may contaminate the difference in fees, proceeds or observed reactions.
use super::*;

#[derive(Serialize)]
struct Outcome {
    added: i64,
    fees: f64,
    price10: i64,
    flow10: [[i64; 2]; 7],
    marked10: f64,
    residual: i64,
    elapsed: usize,
    net_flat: Option<f64>,
}

fn finish(src: &Game<'_>, bot: Operator, closed: f64, end: usize) -> Result<Outcome> {
    let mut g = Game {
        live: src.live.fork(),
        control: None,
        player: src.player.clone(),
        operator: Some(bot),
        step: src.step,
    };
    let start = src.step;
    let mut exited = None;
    let stop = end.min(start + 480);
    let before = timing::counts(&g.live);
    while g.step < start + 20 {
        g.drive_live(g.step + 1, end)?;
        if exited.is_none() && g.player.position == 0 {
            exited = Some(g.step);
            g.operator = None;
        }
    }
    let w = &g.live.market.s.w;
    let price10 = w.book.last;
    let marked10 = g.player.net(w) - closed;
    let after = timing::counts(&g.live);
    let flow10 = std::array::from_fn(|i| std::array::from_fn(|j| after[i][j] - before[i][j]));
    while g.player.position != 0 && g.step < stop {
        g.drive_live(g.step + 1, end)?;
    }
    if src.live.market.job.audit {
        g.audit_account()?;
    }
    let residual = g.player.position;
    let added = g.player.fills[src.player.fills.len()..]
        .iter()
        .filter(|f| f.signed.signum() == src.player.position.signum())
        .map(|f| f.signed.abs())
        .sum::<i64>();
    let fees = (g.player.traded - src.player.traded) as f64 * 0.5;
    let net_flat = (residual == 0).then(|| g.player.net(&g.live.market.s.w) - closed);
    Ok(Outcome {
        added,
        fees,
        price10,
        flow10,
        marked10,
        residual,
        elapsed: exited.unwrap_or(g.step) - start,
        net_flat,
    })
}

pub(super) fn record(g: &Game<'_>, end: usize) -> Result<Option<Value>> {
    let Some(bot) = &g.operator else {
        return Ok(None);
    };
    let Some((other, closed)) = bot.comparison(g.player.position) else {
        return Ok(None);
    };
    let quiet = finish(g, bot.clone(), closed, end)?;
    let test = finish(g, other, closed, end)?;
    if g.live.market.job.audit {
        ensure!(quiet.added == 0, "a control increased exposure");
    }
    Ok(Some(
        json!({"step":g.step,"held":g.player.position,"avg":g.player.average,
              "quiet":quiet,"test":test}),
    ))
}
