use crate::cup_api::*;

// Each account makes its own decisions from its own holdings and public quotes.
pub fn decide(v: &View, mem: &mut Memory) -> Decision {
    let left = v.ticks.saturating_sub(v.tick);
    let mut best_bound = 0usize;
    let mut bound_score = -1.0f64;
    for (i, p) in v.pieces.iter().enumerate() {
        if p.bound && p.odds[4] > bound_score {
            bound_score = p.odds[4];
            best_bound = i;
        }
    }
    let has_bound = bound_score >= 0.0;
    let bound_life = if has_bound { v.pieces[best_bound].expires.saturating_sub(v.tick) } else { 0 };
    let mut target = if mem[0] >= 1.0 && mem[0] <= 5.0 { mem[0] as usize - 1 } else { N };
    if target >= N || !v.books[target].can_equip {
        let mut score = -1e9;
        for p in &v.pieces {
            if p.kind < N && !p.bound {
                let b = &v.books[p.kind];
                let s = p.odds[4] + 0.045 * p.level as f64 - (b.ask.max(0) as f64 / 350_000.0);
                if s > score { score = s; target = p.kind; }
            }
        }
        if target < N { mem[0] = (target + 1) as f64; }
    }

    let mut order = Order::None;
    if target < N {
        let b = &v.books[target];
        if left > 80 && b.free < 120 && b.ask > 0 && b.ask <= 100_000 && v.cash > 1_500_000 {
            let qty = (120 - b.free).min(40).max(0);
            let budget = (v.cash / 3).min(3_000_000);
            if qty > 0 && budget >= b.ask + b.ask / 1000 + 1 {
                order = Order::Buy(target, b.ask, qty, budget);
            }
        }
    }
    if matches!(order, Order::None) {
        for k in 0..N {
            let b = &v.books[k];
            let reserve = if k == target { 120 } else if b.can_equip { 3 } else { 0 };
            let n = b.free - reserve;
            if n > 0 && b.bid > 0 && b.my_ask.1 == 0 {
                order = Order::Ask(k, b.bid, n.min(30));
                break;
            }
        }
    }

    // Build one reusable piece while there is time to recoup the missed seats.
    if target < N && left > 35 {
        let mut main = None;
        for (i,p) in v.pieces.iter().enumerate() {
            if p.kind == target && !p.bound && main.map_or(true, |j: usize| p.level > v.pieces[j].level) { main = Some(i); }
        }
        if let Some(i) = main {
            let p = &v.pieces[i];
            let bind_now = (!has_bound && p.level >= 2 && (p.level >= 8 || v.tick < 100))
                || (p.level >= 8 && (p.durability <= 4 || bound_life < 16));
            if p.can_bind && bind_now && v.cash > p.bind_fee + 500_000 {
                mem[0] = 0.0;
                return Decision { order, action: Act::Bind(i) };
            }
            if p.level < 14 && p.can_upgrade && v.cash > p.upgrade_fee + 500_000 {
                return Decision { order, action: Act::Upgrade(i) };
            }
        }
    }

    let mut best = (f64::NEG_INFINITY, 0usize, 0usize);
    let future_games = (left as f64 / 4.0).max(1.0);
    let crown_value = 2_400_000.0 + (v.cash as f64 / future_games).min(3_000_000.0) * 2.0;
    for (i,p) in v.pieces.iter().enumerate() {
        for (w,&stake) in WAGERS.iter().enumerate() {
            if stake > v.cash { continue; }
            let q = p.odds[w].clamp(0.05, 0.95);
            let crown = q*q*q;
            let pool = 800_000.0 + 7.0 * v.mean_stake.max(0) as f64 + stake as f64;
            let other_pool = (pool - stake as f64).max(0.0);
            let payout = other_pool * (0.45*crown + 0.25*q*q*(1.0-q) + 0.15*q*(1.0-q)) + crown*stake as f64;
            let mut score = payout - stake as f64 + crown_value * crown;
            if !p.bound && p.kind < N {
                score -= (v.books[p.kind].mark.max(0) as f64) * 0.22;
            }
            if score > best.0 { best = (score, i, w); }
        }
    }
    Decision { order, action: Act::Enter(best.1, best.2) }
}

// Continuing always preserves the chance of a crown.
pub fn retreat(_: &Round) -> bool { false }
