use crate::cup_api::*;

fn copies(level: u32) -> i64 {
    let tier = i64::from(level / 5);
    let step = i64::from(level % 5);
    let mut cost = 1 + step / 2;
    for (offset, fixed, increment) in [(0, 3, 0), (1, 35, 15), (2, 180, 45)] {
        let band = (tier - offset).max(0);
        cost += fixed * band * band + step * increment * band;
    }
    cost
}

fn core_kind(v: &View, mem: &mut Memory) -> usize {
    if mem[0] > 0.0 {
        let k = mem[0] as usize - 1;
        if v.pieces
            .iter()
            .any(|g| g.kind == k && (g.level >= 2 || v.books[k].ask > 0))
        {
            mem[2] = v.tick as f64;
        }
        if v.tick < mem[2] as u32 + 28 {
            return k;
        }
    }
    let mut rating = f64::NEG_INFINITY;
    let mut chosen = v
        .books
        .iter()
        .enumerate()
        .filter(|(_, b)| b.can_equip)
        .min_by_key(|(_, b)| if b.ask > 0 { b.ask } else { i64::MAX })
        .map_or(0, |(k, _)| k);
    for piece in &v.pieces {
        if piece.kind == N {
            continue;
        }
        let k = piece.kind;
        let b = v.books[k];
        let p = piece.odds[5].clamp(0.01, 0.99);
        let neutral = (p / (1.0 - p)).ln() - if v.wind == k { 0.47 } else { 0.0 };
        let supply = if b.ask > 0 {
            b.ask
        } else {
            2 * b.mark.max(100_000)
        };
        let cost = supply as f64 / 100_000.0;
        let score = neutral - 0.23 * cost.clamp(0.2, 4.0).ln();
        if score > rating {
            rating = score;
            chosen = k;
        }
    }
    mem[0] = (chosen + 1) as f64;
    mem[2] = v.tick as f64;
    chosen
}

fn fight(v: &View) -> (usize, usize) {
    let mut best = (0, 0);
    let mut best_score = f64::NEG_INFINITY;
    let left = v.ticks.saturating_sub(v.tick);
    let opening = if v.tick < 160 {
        1_500_000.0 * (1.0 - f64::from(v.tick) / 160.0)
    } else {
        0.0
    };
    let title = 3_200_000.0
        + opening
        + v.cash.max(0) as f64 * 0.38
        + 2.0 * v.cash.max(0) as f64 / (1.0 + f64::from(left) / 22.0);
    for (i, g) in v.pieces.iter().enumerate() {
        for (w, &stake) in WAGERS.iter().enumerate() {
            if stake > v.cash {
                break;
            }
            if stake > v.cash / 2 && left > 16 {
                break;
            }
            let p = g.odds[w];
            let semi = (p - 0.05).clamp(0.05, 0.95);
            let fin = (p - 0.095).clamp(0.05, 0.95);
            let crown = p * semi * fin;
            let other = v.mean_stake as f64;
            let purse = 800_000.0 + 7.0 * other;
            let money = crown * (stake as f64 + 0.45 * purse)
                + (p * semi - crown) * 0.25 * (purse + stake as f64 - other)
                + (p - p * semi) * 0.15 * (purse + stake as f64 - other)
                - stake as f64;
            let wear = if g.kind < N && !g.bound {
                let b = v.books[g.kind];
                (b.ask.max(b.mark).max(0) as f64) * (1.0 + g.level as f64 * 0.35)
            } else {
                0.0
            };
            let score = crown + (money - 0.33 * wear) / title;
            if score > best_score {
                best_score = score;
                best = (i, w);
            }
        }
    }
    best
}

pub fn decide(v: &View, mem: &mut Memory) -> Decision {
    let k = core_kind(v, mem);
    let b = v.books[k];
    let left = v.ticks - v.tick;
    let fighter = fight(v);
    let mut action = Act::Enter(fighter.0, fighter.1);
    let best = v
        .pieces
        .iter()
        .enumerate()
        .filter(|(_, g)| g.kind == k && !g.bound)
        .max_by_key(|(_, g)| (g.level, g.durability));
    let current_bound = v
        .pieces
        .iter()
        .filter(|g| g.kind == k && g.bound)
        .max_by_key(|g| g.level);
    let level = best.map_or(0, |(_, p)| p.level);
    let bound_left = current_bound.map_or(0, |p| p.expires.saturating_sub(v.tick));
    let price = b.ask.max(1);
    // Price each additional tier against this wallet. Keep a reserve to fund the first fights.
    let reserve = if v.starts < 8 { 680_000 } else { 1_300_000 };
    let spendable = (v.cash - reserve).max(0);
    let attainable = b.free + spendable / price;
    let mut goal = level;
    let mut needed = 0;
    for j in level + 1..=22 {
        let c = copies(j);
        if (j > 9 && needed + c > attainable * 3 / 4) || (left < 35 && needed + c > b.free + 8) {
            break;
        }
        needed += c;
        goal = j;
        if j >= 9 && bound_left > 50 && current_bound.is_some_and(|p| j >= p.level + 1) {
            break;
        }
    }
    if let Some((i, g)) = best {
        let still_live = left >= 6;
        let spare_time = current_bound.is_some_and(|bg| bg.level >= level && bound_left > 65);
        if g.can_upgrade
            && (level < goal || (level < 15 && (g.durability <= 4 || bound_left < 5)))
            && still_live
            && !(spare_time && lvl_below_field(g, current_bound))
        {
            action = Act::Upgrade(i);
        } else if g.can_bind
            && level >= 1
            && left > 8
            && g.durability <= 4
            && current_bound.is_none_or(|p| p.level < level || bound_left < 5)
        {
            action = Act::Bind(i);
        }
    }

    let needed_for_core = (needed + i64::from(level == 0) + 2 - b.free).max(0);
    let mut cash_budget = (spendable * 3 / 5).min((v.cash - 150_000).max(0));
    if level < 3 && current_bound.is_none() {
        // Protect a usable first weapon when the opening book is thin.
        cash_budget = cash_budget.max((v.cash - 100_000).max(0) * 3 / 4);
    }
    let mut order = Order::None;
    if b.ask > 0 && left > 24 && needed_for_core > 0 && cash_budget > price && goal > level {
        let limit = price.saturating_mul(115) / 100 + 1;
        let qty = needed_for_core.min((cash_budget / price).max(1)).min(220);
        order = Order::Buy(k, limit, qty, cash_budget);
    } else {
        // Turn surplus drops into working cash, including while about to take a seat.
        let mut max_proceeds = 0;
        for (j, book) in v.books.iter().enumerate() {
            if j == k || book.bid <= 0 || book.free <= 0 {
                continue;
            }
            let spare = (book.free - i64::from(book.can_equip)).max(0);
            let value = spare * book.bid;
            if value > max_proceeds {
                max_proceeds = value;
                order = Order::Ask(j, book.bid, spare + book.my_ask.1);
            }
        }
    }
    if b.ask <= 0
        && needed_for_core > 0
        && left > 32
        && b.my_bid.1 == 0
        && cash_budget > 0
        && (matches!(order, Order::None) || (current_bound.is_none() && level < 3))
    {
        let price = (b.mark.max(b.bid).max(1) * 108 / 100 + 1).max(b.bid + 1);
        let qty = (cash_budget / (price + price / 3500 + 2))
            .min(needed_for_core)
            .min(40);
        if qty > 0 {
            order = Order::Bid(k, price, qty);
        }
    }
    if b.my_bid.1 > 0 && v.cash < 250_000 && left < 32 {
        order = Order::CancelBid(k);
    }
    // Allow freshly purchased inputs to cool before locking a nearly-worn main at a lower grade.
    if let Act::Bind(i) = action {
        let g = v.pieces[i];
        let missing = (g.upgrade_copies - b.ready).max(0);
        let incoming = (b.free - b.ready).max(0);
        let offered = match order {
            Order::Buy(_, _, qty, budget) => qty.min(budget / price),
            _ => 0,
        };
        if left > 32
            && goal > level
            && missing > 0
            && missing <= incoming + offered
            && v.tick >= mem[3] as u32 + 8
        {
            action = Act::Rest;
            mem[3] = v.tick as f64;
        }
    }
    Decision { order, action }
}
fn lvl_below_field(g: &Piece, bound: Option<&Piece>) -> bool {
    bound.is_some_and(|p| g.level + 1 <= p.level)
}
pub fn retreat(r: &Round) -> bool {
    r.tick + 28 < r.ticks
        && r.cash < 350_000
        && r.stake >= 400_000
        && r.win_vs.iter().copied().fold(0.0_f64, f64::max) < 0.18
}
