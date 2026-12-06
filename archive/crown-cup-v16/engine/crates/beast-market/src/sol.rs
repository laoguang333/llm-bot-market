use crate::cup_api::*;

const WIND: [usize; N] = [2, 3, 1, 0, 4];
const LEVEL_LOG_ODDS: f64 = 0.1823215568;
const WIND_LOG_ODDS: f64 = 0.5493061443;
const MAX_LEVEL: u32 = 15;
const PURSE: f64 = 800_000.0;

#[derive(Clone, Copy)]
struct ResultEstimate {
    crowns: f64,
    cash: f64,
    top_four: f64,
}

fn result(win: f64, wager: i64, others: f64) -> ResultEstimate {
    // Recent appearances mix all three rounds. The stronger share of the field grows in each round.
    let first = (win + 0.12 * (0.75 - win)).clamp(0.05, 0.95);
    let semi = (win - 0.012 - 0.07 * (win - 0.55)).clamp(0.05, 0.95);
    let final_win = (win - 0.026 - 0.14 * (win - 0.55)).clamp(0.05, 0.95);
    let finals = first * semi;
    let crowns = finals * final_win;
    let stake = wager as f64;
    let pool = PURSE + stake + others * 7.0;
    let beaten = (pool - others * 1.35).max(0.0);
    let cash = crowns * (stake + 0.45 * (pool - stake))
        + (finals - crowns) * 0.25 * beaten
        + (first - finals) * 0.15 * beaten
        - stake;
    ResultEstimate {
        crowns,
        cash,
        top_four: first,
    }
}

fn copies(level: u32) -> i64 {
    let target = i64::from(level) + 1;
    let band = target / 5;
    let within = target % 5;
    let second = (band - 1).max(0);
    let third = (band - 2).max(0);
    1 + within / 2
        + 3 * band * band
        + 35 * second * second
        + 15 * within * second
        + 180 * third * third
        + 45 * within * third
}

fn forge_cost(level: u32) -> i64 {
    2500 * i64::from(level.min(2) + 1)
}

fn logistic(log_odds: f64) -> f64 {
    (1.0 / (1.0 + (-log_odds).exp())).clamp(0.05, 0.95)
}

fn boost(level: u32, wager: i64) -> f64 {
    let stake = wager as f64;
    let level = f64::from(level) * LEVEL_LOG_ODDS / 3.0_f64.ln();
    (1.65 + 0.25 * level / (1.0 + level)) * 3.0_f64.ln() * stake / (120_000.0 + stake)
}

// Back out our own wager, level and wind to compare attainable upgrades.
fn neutral_odds(view: &View, memory: &mut Memory) -> [f64; N] {
    let mut current = [None; N];
    for piece in view.pieces.iter().filter(|piece| piece.kind < N) {
        let Some((tier, &odds)) = piece
            .odds
            .iter()
            .enumerate()
            .find(|&(_, &p)| p > 0.11 && p < 0.89)
        else {
            continue;
        };
        let quality = 0.5 - (odds - 0.5).abs();
        if current[piece.kind].is_some_and(|(_, old_quality)| quality <= old_quality) {
            continue;
        }
        let wind = if piece.kind == view.wind {
            WIND_LOG_ODDS
        } else {
            0.0
        };
        let neutral = (odds / (1.0 - odds)).ln()
            - f64::from(piece.level) * LEVEL_LOG_ODDS
            - boost(piece.level, WAGERS[tier])
            - wind;
        current[piece.kind] = Some((neutral, quality));
    }
    let unarmed = view.pieces[0].odds[0].clamp(0.055, 0.94);
    let field = (unarmed / (1.0 - unarmed)).ln();
    std::array::from_fn(|kind| {
        if let Some((neutral, _)) = current[kind] {
            memory[kind] = neutral;
            memory[N + kind] = field;
            memory[2 * N + kind] = 1.0;
            neutral
        } else if memory[2 * N + kind] > 0.0 {
            memory[kind] + (field - memory[N + kind]).clamp(-0.5, 0.5)
        } else {
            field + [0.45, 0.32, 0.59, 0.85, 0.73][kind]
        }
    })
}

fn materials_cap(view: &View, memory: &mut Memory) -> [i64; N] {
    std::array::from_fn(|kind| {
        let book = view.books[kind];
        let observed = if book.ask > 0 {
            book.ask
        } else {
            book.mark.max(1)
        };
        let previous = &mut memory[3 * N + kind];
        if *previous == 0.0 {
            *previous = observed as f64;
        } else {
            let signed_gap = observed as f64 - *previous;
            let adjustment = if signed_gap < 0.0 { 0.14 } else { 0.035 };
            *previous += signed_gap * adjustment;
        }
        (1.15 * *previous) as i64
    })
}

fn cash_value(view: &View, cash: i64) -> f64 {
    let games_left = f64::from((view.ticks.saturating_sub(view.tick) / 4).max(1));
    let cash = cash as f64;
    let spare_per_game = (cash - 2_000_000.0).max(0.0) / games_left;
    let shadow = 600_000.0 + 0.38 * cash + 24.0 * spare_per_game;
    1.0 / shadow
}

fn utility(view: &View, result: ResultEstimate, cash_weight: f64) -> f64 {
    let material_price = view
        .books
        .iter()
        .map(|book| book.mark.max(0) as f64)
        .sum::<f64>()
        / N as f64;
    let extra = if view.tick >= view.ticks.div_ceil(2) {
        result.crowns
    } else {
        0.0
    };
    result.crowns + cash_weight * (result.cash + 3.2 * material_price * (result.top_four + extra))
}

fn project_value(view: &View, neutral: f64, kind: usize, level: u32, from: u32, cash: i64) -> f64 {
    let until = view.ticks.saturating_sub(from) / 4;
    let games = until.clamp(1, 36);
    let favorable = (0..games)
        .filter(|i| WIND[((from + i * 4) / 48) as usize % N] == kind)
        .count();
    let wind = favorable as f64 / f64::from(games);
    let score = neutral + LEVEL_LOG_ODDS * f64::from(level);
    let cash_weight = cash_value(view, cash);
    WAGERS
        .iter()
        .take_while(|&&stake| stake <= cash)
        .map(|&stake| {
            let log_odds = score + boost(level, stake);
            let normal = result(logistic(log_odds), stake, view.mean_stake as f64);
            let lit = result(
                logistic(log_odds + WIND_LOG_ODDS),
                stake,
                view.mean_stake as f64,
            );
            (1.0 - wind) * utility(view, normal, cash_weight)
                + wind * utility(view, lit, cash_weight)
        })
        .fold(f64::NEG_INFINITY, f64::max)
}

#[derive(Clone, Copy)]
struct Project {
    kind: usize,
    level: u32,
    main: Option<usize>,
    materials: i64,
    fees: i64,
    score: f64,
}

fn project(view: &View, neutral: &[f64; N], live: Option<&Piece>) -> Option<Project> {
    let left = view.ticks.saturating_sub(view.tick);
    if left < 20 {
        return None;
    }
    let replace_at = live.map_or(view.tick, |piece| piece.expires.saturating_sub(3));
    let cash_weight = cash_value(view, view.cash);
    let fallback = view.pieces[0].odds[0].powi(3);
    let mut best = None;
    for (kind, book) in view
        .books
        .iter()
        .enumerate()
        .filter(|(_, book)| book.can_equip)
    {
        let main = view
            .pieces
            .iter()
            .enumerate()
            .filter(|(_, piece)| piece.kind == kind && !piece.bound)
            .max_by_key(|(_, piece)| (piece.level, piece.durability))
            .map(|(i, _)| i);
        let level = main.map_or(0, |i| view.pieces[i].level);
        let durability = main.map_or(0, |i| view.pieces[i].durability);
        let fresh_main = i64::from(main.is_none() || (level == 0 && durability == 8));
        let mut materials = fresh_main;
        let mut fees = 0;
        let unit = if book.ask > 0 {
            book.ask
        } else {
            book.mark.max(1) * 5 / 4
        };
        let min_keep = if live.is_some() { 750_000 } else { 400_000 };
        let limit = ((view.cash - min_keep).max(0) as f64 * 0.55) as i64;
        for target in level..=MAX_LEVEL.max(level) {
            let upgrades = target - level;
            let binding = 10_000 * i64::from(4 + 20 * (target / 5).pow(2) + target % 5) / 4;
            let missing = (materials - book.free).max(0);
            let costs = missing * unit + fees + binding;
            let from = replace_at.max(view.tick + upgrades + 1);
            if costs <= limit || (missing == 0 && costs + 100_000 <= view.cash) {
                let ordinary_games = (durability + 4 * upgrades).saturating_sub(4) / 3;
                let used = (view.ticks.saturating_sub(from) / 4).clamp(1, 36 + ordinary_games);
                let advantage =
                    project_value(view, neutral[kind], kind, target, from, view.cash - costs);
                // Compare complete equipment cycles, including construction time and funding.
                let friction =
                    (costs as f64 * cash_weight + 0.22 * f64::from(upgrades + 1)) / f64::from(used);
                let score = advantage - fallback - friction;
                if best.is_none_or(|other: Project| score > other.score) {
                    best = Some(Project {
                        kind,
                        level: target,
                        main,
                        materials,
                        fees,
                        score,
                    });
                }
            }
            materials += copies(target);
            fees += forge_cost(target);
        }
    }
    best
}

fn entry(view: &View, project: Option<Project>, cash: i64) -> Act {
    let cash_weight = cash_value(view, cash);
    let mut best = (f64::NEG_INFINITY, 0, 0);
    for (i, piece) in view.pieces.iter().enumerate() {
        for (tier, &stake) in WAGERS
            .iter()
            .enumerate()
            .take_while(|&(_, &stake)| stake <= cash)
        {
            let mut score = utility(
                view,
                result(piece.odds[tier], stake, view.mean_stake as f64),
                cash_weight,
            );
            if !piece.bound && piece.kind < N {
                score -= 0.004;
                if project.is_some_and(|plan| {
                    plan.kind == piece.kind && piece.level == 0 && piece.durability == 8
                }) {
                    score -= 0.013;
                }
            }
            if score > best.0 {
                best = (score, i, tier);
            }
        }
    }
    Act::Enter(best.1, best.2)
}

pub fn decide(view: &View, memory: &mut Memory) -> Decision {
    let neutral = neutral_odds(view, memory);
    let purchase_cap = materials_cap(view, memory);
    let live = view
        .pieces
        .iter()
        .filter(|piece| piece.bound)
        .max_by(|a, b| a.odds[4].total_cmp(&b.odds[4]));
    let plan = project(view, &neutral, live);
    let mut order = Order::None;
    let mut cash = view.cash;
    let mut craft = None;
    if let Some(plan) = plan {
        let book = view.books[plan.kind];
        let need = (plan.materials - book.free).max(0);
        let time_left = view.ticks.saturating_sub(view.tick);
        let life = live.map_or(0, |piece| piece.expires.saturating_sub(view.tick));
        // A healthy bound piece gives us time to wait for a better quote.
        if need > 0
            && book.ask > 0
            && time_left > 25
            && (life < 55 || book.ask <= purchase_cap[plan.kind])
        {
            let fee_reserve = plan.fees + 200_000;
            let limit = (book.ask * 108 / 100).max(book.ask);
            let all_in = limit + limit / 5000 + 1;
            let budget = (need * all_in).min((cash - fee_reserve).max(0));
            let quantity = need.min(budget / all_in);
            if quantity > 0 {
                order = Order::Buy(plan.kind, limit, quantity, budget);
                cash -= budget;
            }
        }
        if let Some(i) = plan.main {
            let piece = &view.pieces[i];
            let desirable = live.is_none_or(|bound| {
                piece.odds[4] + 0.026 * f64::from(plan.level.saturating_sub(piece.level))
                    > bound.odds[4] + 0.024
            });
            let planning_window = plan.level.saturating_sub(piece.level) + 10;
            if piece.can_upgrade
                && piece.upgrade_fee <= cash
                && piece.level < plan.level
                && (life <= planning_window || desirable)
                && (need == 0 || life <= planning_window || piece.durability <= 7)
            {
                craft = Some(Act::Upgrade(i));
            } else if piece.can_bind
                && piece.bind_fee <= cash
                && piece.durability <= 5
                && time_left > 16
                && (life <= 8 || desirable)
            {
                // A table consumes at most four durability. Bind before that buffer runs out.
                craft = Some(Act::Bind(i));
            }
        }
    }

    let action = craft.unwrap_or_else(|| entry(view, plan, cash));
    if matches!(order, Order::None) {
        let equipped_base = match action {
            Act::Enter(i, _)
                if view.pieces[i].level == 0
                    && !view.pieces[i].bound
                    && view.pieces[i].durability == 8 =>
            {
                Some(view.pieces[i].kind)
            }
            _ => None,
        };
        let sale = view
            .books
            .iter()
            .enumerate()
            .filter_map(|(kind, book)| {
                if book.bid <= 0 || plan.is_some_and(|plan| plan.kind == kind) {
                    return None;
                }
                let keep = if book.can_equip { 14 } else { 0 };
                let qty =
                    (book.ready - keep - i64::from(equipped_base == Some(kind))).min(book.bid_qty);
                (qty > 0).then_some((book.bid * qty, kind, book.bid, qty))
            })
            .max_by_key(|sale| sale.0);
        if let Some((_, kind, price, qty)) = sale {
            order = Order::Ask(kind, price, qty);
        }
    }
    Decision { order, action }
}

pub fn retreat(_: &Round) -> bool {
    false
}
