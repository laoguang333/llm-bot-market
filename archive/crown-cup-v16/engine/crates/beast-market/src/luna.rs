use crate::cup_api::*;

fn wager_for(cash: i64) -> usize {
    let mut tier = 0;
    for (i, amount) in WAGERS.iter().enumerate() {
        if *amount <= cash {
            tier = i;
        }
    }
    tier
}

fn improved_odds(p: f64) -> f64 {
    let p = p.clamp(0.0, 0.95);
    let odds = p / (1.0 - p) * 1.2;
    (odds / (1.0 + odds)).min(0.95)
}

fn reload_cash(view: &View) -> (Order, i64) {
    const TARGET_CASH: i64 = 1_600_000;
    let deficit = TARGET_CASH - view.cash;
    if deficit <= 0 {
        return (Order::None, 0);
    }

    let mut best_order = Order::None;
    let mut best_proceeds = 0;
    for k in 0..N {
        let book = view.books[k];
        let reserve = if book.can_equip { 2 } else { 0 };
        let surplus = book.ready - reserve;
        if surplus <= 0 || book.bid <= 0 || book.bid_qty <= 0 {
            continue;
        }
        let fee = book.bid / 5_000 + i64::from(book.bid % 5_000 != 0);
        let net = book.bid - fee;
        if net <= 0 {
            continue;
        }
        let need = (deficit + net - 1) / net;
        let qty = surplus.min(book.bid_qty).min(need);
        let proceeds = qty * net;
        if qty > 0 && proceeds > best_proceeds {
            best_order = Order::Ask(k, book.bid, qty);
            best_proceeds = proceeds;
        }
    }
    (best_order, best_proceeds)
}

pub fn decide(view: &View, _: &mut Memory) -> Decision {
    let (order, proceeds) = reload_cash(view);
    let available_after_order = view.cash + proceeds;
    let wager = wager_for(available_after_order).min(6);
    let mut best = 0usize;
    let mut best_odds = f64::NEG_INFINITY;

    for (i, piece) in view.pieces.iter().enumerate() {
        if !piece.bound && piece.qty <= 0 {
            continue;
        }
        let odds = piece.odds[wager];
        let previous = view.pieces[best];
        if odds > best_odds
            || ((odds - best_odds).abs() < 1e-10
                && (piece.bound && !previous.bound
                    || (piece.bound == previous.bound && piece.durability > previous.durability)))
        {
            best = i;
            best_odds = odds;
        }
    }

    // Upgrade only when the next grade would materially improve the best
    // currently playable matchup; cheap levels are preferred over deep crafts.
    let mut upgrade = None;
    let mut upgrade_odds = best_odds + 0.01;
    for (i, piece) in view.pieces.iter().enumerate() {
        if !piece.can_upgrade || piece.qty <= 0 || piece.upgrade_copies > 2 {
            continue;
        }
        let projected = improved_odds(piece.odds[wager]);
        if projected > upgrade_odds {
            upgrade = Some(i);
            upgrade_odds = projected;
        }
    }

    let action = if available_after_order < WAGERS[6] {
        Act::Rest
    } else if let Some(i) = upgrade {
        Act::Upgrade(i)
    } else if view.pieces[best].can_bind && view.pieces[best].qty > 0 {
        Act::Bind(best)
    } else {
        Act::Enter(best, 6)
    };
    Decision {
        order,
        action,
    }
}

pub fn retreat(_: &Round) -> bool {
    false
}
