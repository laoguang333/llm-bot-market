use crate::championship::{Championship, Entry};
use crate::{bots, exchange::Exchange, model::*};
use anyhow::Result;
use rand::{seq::SliceRandom, Rng};
use serde::Serialize;
use serde_json::json;
use std::io::Write;

pub fn event(out: &mut impl Write, row: serde_json::Value) -> Result<()> {
    serde_json::to_writer(&mut *out, &row)?;
    writeln!(out)?;
    Ok(())
}

pub fn probability(a: Gear, b: Gear, leopard_bonus: f64) -> f64 {
    let species = match (a.kind, b.kind) {
        (Kind::Mouse, Kind::Elephant) => 1.,
        (Kind::Elephant, Kind::Mouse) => -1.,
        (x, y) => (x as i32 - y as i32) as f64 / 4.,
    };
    let featured = i32::from(a.kind == Kind::Leopard) - i32::from(b.kind == Kind::Leopard);
    let advantage =
        f64::from(a.level) - f64::from(b.level) + species + f64::from(featured) * leopard_bonus;
    1. / (1. + 3_f64.powf(-advantage))
}

pub fn bout_probability(a: Loadout, b: Loadout, bonus: f64, unarmed_base: f64) -> f64 {
    let against = |g: Gear| {
        let level = f64::from(g.level) + if g.kind == Kind::Leopard { bonus } else { 0. };
        1. / (1. + (1. - unarmed_base) / unarmed_base * 3_f64.powf(level))
    };
    match (a, b) {
        (Loadout::Equipped(x), Loadout::Equipped(y)) => probability(x, y, bonus),
        (Loadout::Unarmed, Loadout::Unarmed) => 0.5,
        (Loadout::Unarmed, Loadout::Equipped(g)) => against(g),
        (Loadout::Equipped(g), Loadout::Unarmed) => 1. - against(g),
    }
}

#[derive(Default, Serialize)]
pub struct Ledger {
    #[serde(skip_serializing_if = "is_zero")]
    pub withdrawn_stakes: i64,
    pub staked_cents: i64,
    pub distributed_stakes: i64,
    pub champion_principal: i64,
    #[serde(skip)]
    pub public_loadouts: crate::use_value::Appearances,
    pub minted_points: [i64; 5],
    pub worn_points: [i64; 5],
    pub expired_points: [i64; 5],
    pub expired_equipment: u32,
    pub recovered_points: [i64; 5],
    pub base_prizes: i64,
    pub minted_cash_cents: i64,
    pub unarmed_starts: u32,
    pub unarmed_with_ready_gear: u32,
    pub entry_fees: i64,
    pub forged: u64,
    pub tables: u32,
    pub duels: u32,
    pub duels_by_round: [u32; 3],
    pub retreats: u32,
    pub broken_retirements: u32,
    pub eliminations: u32,
    pub field: [u32; 5],
    pub drops_by_kind: [u64; 5],
    pub produced_units: [i64; 5],
    pub extracted_units: [i64; 5],
    pub audits: u32,
}
fn is_zero(n: &i64) -> bool {
    *n == 0
}
struct Seat {
    id: usize,
    gear: Loadout,
    permanent: bool,
    stake: i64,
    refunded: i64,
    start_points: i64,
    title_value: f64,
    cargo: [i64; 5],
}
impl Seat {
    fn entry(&self) -> Entry {
        Entry {
            gear: self.gear,
            permanent: self.permanent,
            stake: self.stake,
        }
    }
}

pub struct Table {
    season_ticks: u32,
    pub opening_forecast: Option<[f64; 8]>,
    recipe: Recipe,
    pub id: u32,
    pub start: u32,
    pub unlock: u32,
    next_round: u32,
    pub purse: i64,
    pub stakes: i64,
    pub wind: Option<Kind>,
    championship: Option<Championship>,
    drop_lots: crate::championship::Awards,
    bonus: f64,
    pub rules: ArenaRules,
    pub beast_loot: bool,
    unarmed_base: f64,
    leopard_drop_chance: f64,
    seats: Vec<Seat>,
    alive: Vec<usize>,
    out: Vec<usize>,
    pub pool: [i64; 5],
}

impl Table {
    pub fn open<T: Copy + Into<Entry>>(
        id: u32,
        tick: u32,
        players: &[(usize, T)],
        ex: &mut Exchange,
        cfg: &Config,
        ledger: &mut Ledger,
    ) -> Self {
        assert_eq!(players.len(), 8);
        assert!(ex.treasury >= cfg.table_subsidy());
        let mut seats = Vec::with_capacity(8);
        let mut stakes = 0;
        for &(account, choice) in players {
            let Entry {
                gear,
                permanent,
                stake,
            } = choice.into();
            assert!(stake >= 0 && (cfg.championship.is_some() || (stake == 0 && !permanent)));
            if gear == Loadout::Unarmed {
                let a = &ex.accounts[account];
                if a.permanent.values().any(|record| record.lasts_through(tick + cfg.lock_ticks)) || a.bag
                    .keys()
                    .any(|asset| matches!(asset, Asset::Gear(g) if a.can_equip(g.kind) && a.ready_gear(*g) > 0))
                {
                    ledger.unarmed_with_ready_gear += 1;
                }
            }
            if ex.recipe != Recipe::FiveLevelTiers {
                ex.cancel_all(account, tick);
            }
            let a = &mut ex.accounts[account];
            assert!(a.unlock <= tick);
            match gear {
                Loadout::Equipped(g) => {
                    assert!(a.can_equip(g.kind) && g.durability > 0);
                    if !permanent && a.match_purchase.is_some_and(|(bought, _, _)| bought == g) {
                        a.match_uses += 1;
                        a.match_purchase = None;
                    }
                    if ex.trace_routes {
                        let owned = a.owned_gear(g);
                        let prior = a.fielded_kinds;
                        for r in a.material_routes() {
                            r.enter(g, permanent, owned, tick, prior);
                        }
                        a.fielded_kinds |= 1 << g.kind as u8;
                    }
                    if permanent {
                        let record = a
                            .permanent
                            .get_mut(&g)
                            .expect("bound equipment owned by participant");
                        assert!(record.lasts_through(tick + cfg.lock_ticks));
                        record.starts += 1;
                    } else {
                        assert!(a.ready_gear(g) > 0);
                        a.add(Asset::Gear(g), -1);
                    }
                }
                Loadout::Unarmed => {
                    assert!(!permanent);
                    assert_eq!(cfg.arena_rules, ArenaRules::Open);
                    ledger.unarmed_starts += 1;
                }
            }
            assert!(stake <= a.cash - cfg.entry_fee_cents);
            let title_value = a.title_value(a.cash, tick, cfg);
            a.cash -= cfg.entry_fee_cents + stake;
            a.stats.staked += stake;
            stakes += stake;
            a.unlock = tick + cfg.lock_ticks;
            a.stats.starts += 1;
            seats.push(Seat {
                id: account,
                gear,
                permanent,
                stake,
                refunded: 0,
                title_value,
                start_points: match gear {
                    Loadout::Equipped(g) => cfg.recipe().points(Asset::Gear(g)),
                    Loadout::Unarmed => 0,
                },
                cargo: [0; 5],
            });
        }
        ledger.entry_fees += cfg.entry_fee_cents * 8;
        ledger.staked_cents += stakes;
        let purse = cfg.purse_at(tick);
        if cfg.arena_rules == ArenaRules::Open {
            ledger.minted_cash_cents += purse;
        } else {
            ex.treasury -= cfg.table_subsidy();
        }
        ledger.tables += 1;
        let featured = cfg.leopard_event(tick);
        Self {
            opening_forecast: None,
            id,
            start: tick,
            unlock: tick + cfg.lock_ticks,
            recipe: cfg.recipe(),
            next_round: 1,
            rules: cfg.arena_rules,
            beast_loot: cfg.beast_loot,
            unarmed_base: cfg.unarmed_win_chance,
            purse,
            stakes,
            wind: cfg.championship.map(|c| c.wind(tick)),
            championship: cfg.championship,
            drop_lots: cfg
                .championship
                .map(|c| c.drops(tick, cfg.ticks))
                .unwrap_or_default(),
            bonus: if featured {
                cfg.featured_level_bonus
            } else {
                0.
            },
            leopard_drop_chance: if featured {
                cfg.leopard_drop_chance
            } else {
                0.
            },
            season_ticks: cfg.ticks,
            seats,
            alive: (0..8).collect(),
            out: Vec::new(),
            pool: [0; 5],
        }
    }
    pub fn odds(&self, a: Loadout, b: Loadout) -> f64 {
        bout_probability(a, b, self.bonus, self.unarmed_base)
    }
    fn seat_odds(&self, a: usize, b: usize) -> f64 {
        match self.championship {
            Some(c) => c.odds(
                self.seats[a].entry(),
                self.seats[b].entry(),
                self.wind.unwrap(),
                self.unarmed_base,
            ),
            None => self.odds(self.seats[a].gear, self.seats[b].gear),
        }
    }
    fn championship_retreat(&self, i: usize, ex: &Exchange) -> bool {
        let seat = &self.seats[i];
        let a = &ex.accounts[seat.id];
        let others = (self.alive.len() - 1) as f64;
        let mut win = 0.;
        let mut other_stake = 0.;
        for &j in &self.alive {
            if j != i {
                win += self.seat_odds(i, j) / others;
                other_stake += self.seats[j].stake as f64 / others;
            }
        }
        let pool = (self.purse + self.stakes) as f64;
        let top = seat.stake as f64
            + 0.45 * (pool - seat.stake as f64)
            + seat.title_value
            + f64::from(self.drop_lots.champion_extra)
                * crate::adaptive::expected_drop(
                    ex.drop_history.values(crate::adaptive::cargo_prices(ex)),
                    a.patience,
                );
        let second = 0.25 * (pool - other_stake);
        let fourth = 0.15 * (pool - other_stake);
        let wear = |wins: u32| match seat.gear {
            Loadout::Equipped(g) if !seat.permanent && g.durability > wins => {
                let asset = Asset::Gear(g);
                let price = ex.best(asset, bot_api::Side::Buy).unwrap_or_else(|| {
                    if a.equipment_planner {
                        ex.books
                            .get(&asset)
                            .and_then(|b| b.tape.last())
                            .map_or(0, |t| t.price)
                    } else {
                        ex.reference(asset)
                    }
                });
                price as f64 / f64::from(g.durability)
                    * (win + (1. - win) * f64::from((g.durability - wins).min(2)))
            }
            _ => 0.,
        };
        let final_gain = win * (top - second);
        if self.alive.len() == 2 {
            return final_gain < wear(0);
        }
        let bye = if self.alive.len() == 3 { 1. / 3. } else { 0. };
        let semi_gain = win * (second - fourth + (final_gain - wear(1)).max(0.)) - wear(0);
        (1. - bye) * semi_gain + bye * (second - fourth + (final_gain - wear(0)).max(0.)) < 0.
    }
    fn cashout_options(&self, i: usize, ex: &Exchange) -> (f64, f64) {
        use crate::cashout::{durability, Field, Payoffs};
        let rules = self.championship.unwrap();
        let seat = &self.seats[i];
        let mut entries = [seat.entry(); 4];
        for (slot, &j) in (1..).zip(self.alive.iter().filter(|&&j| j != i)) {
            entries[slot] = self.seats[j].entry();
        }
        let field = Field::new(
            &entries[..self.alive.len()],
            rules,
            self.wind.unwrap(),
            self.unarmed_base,
        );
        let wear_per_point = match seat.gear {
            Loadout::Equipped(g) if !seat.permanent && g.durability > 0 => {
                let base = self.recipe.base(g.kind);
                let unit = ex.best(Asset::Gear(base), bot_api::Side::Buy).unwrap_or(0);
                unit as f64 * self.recipe.invested(g.level) as f64
                    / f64::from(self.recipe.at_level(base, g.level).durability)
            }
            _ => 0.,
        };
        let extra = f64::from(self.drop_lots.champion_extra);
        let bonus = if extra == 0. {
            0.
        } else {
            extra
                * crate::adaptive::expected_drop(
                    ex.drop_history.values(crate::adaptive::cargo_prices(ex)),
                    ex.accounts[seat.id].patience,
                )
        };
        field.options(Payoffs {
            rules: rules.cashout.unwrap(),
            pot: (self.purse + self.stakes) as f64,
            stake: seat.stake,
            crown_extra: seat.title_value + bonus,
            durability: durability(seat.gear),
            wear_per_point,
        })
    }
    pub fn inventory(&self, points: &mut [i64; 5]) {
        for s in &self.seats {
            for (total, units) in points.iter_mut().zip(s.cargo) {
                *total += units * Gear::new(Kind::Mouse).points();
            }
            if s.permanent {
                continue;
            }
            if let Loadout::Equipped(g) = s.gear {
                points[g.kind as usize] += self.recipe.points(Asset::Gear(g));
            }
        }
        for (total, q) in points.iter_mut().zip(self.pool) {
            *total += q;
        }
    }
    // Cargo and combat results are visible at the table. Only the extra event drop is hidden.
    pub fn cargo_outlook(&self, id: usize, prices: [i64; 5]) -> (f64, f64) {
        let mut own = 0.;
        let mut others = 0.;
        for &i in &self.alive {
            let seat = &self.seats[i];
            let value = seat
                .cargo
                .iter()
                .zip(prices)
                .map(|(q, p)| q * p)
                .sum::<i64>() as f64;
            if seat.id == id {
                own = value;
            } else {
                others += value;
                if let Loadout::Equipped(g) = seat.gear {
                    let remaining = Gear {
                        durability: g.durability.saturating_sub(2),
                        ..g
                    };
                    let units = 1
                        + (seat.start_points - remaining.points())
                            / (2 * Gear::new(g.kind).points());
                    others += (units * prices[g.kind as usize]) as f64;
                }
            }
        }
        (own, others / (self.alive.len() - 1) as f64)
    }
    fn wear(&mut self, i: usize, n: u32, ledger: &mut Ledger) {
        if self.seats[i].permanent {
            return;
        }
        let Loadout::Equipped(g) = &mut self.seats[i].gear else {
            return;
        };
        let before = self.recipe.points(Asset::Gear(*g));
        g.durability = g.durability.saturating_sub(n);
        ledger.worn_points[g.kind as usize] += before - self.recipe.points(Asset::Gear(*g));
    }
    pub fn advance(
        &mut self,
        tick: u32,
        ex: &mut Exchange,
        ledger: &mut Ledger,
        rng: &mut impl Rng,
        out: &mut impl Write,
    ) -> Result<()> {
        if self.alive.len() < 2
            || tick
                != self.start
                    + (u64::from(self.unlock - self.start) * u64::from(self.next_round) / 4) as u32
        {
            return Ok(());
        }
        self.alive.shuffle(rng);
        if self.next_round > 1 {
            // Broken gear retires first. Other survivors see preceding withdrawals;
            // the last remaining player has already won and gets no withdrawal prompt.
            let mut turns = self.alive.clone();
            if !self.beast_loot {
                turns.sort_by_key(|&i| !self.seats[i].gear.broken());
            }
            let terms = self.championship.and_then(|c| c.cashout);
            for i in turns {
                // Two remaining semifinalists qualify for the final, including its better offer.
                if self.alive.len() == 1
                    || (terms.is_some() && self.next_round == 2 && self.alive.len() == 2)
                {
                    break;
                }
                let s = &self.seats[i];
                let retreat = if let Some(team)=ex.accounts[s.id].cup_team {
                    let rules=self.championship.unwrap();
                    let mut rivals:Vec<_>=self.alive.iter().filter(|&&j|j!=i).map(|&j|{
                        let other=self.seats[j].entry();
                        (rules.odds(s.entry(),other,self.wind.unwrap(),self.unarmed_base),other.stake)
                    }).collect();
                    rivals.sort_by(|a,b|a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)));
                    let (win_vs,rival_stakes)=rivals.into_iter().unzip();
                    crate::cup::retreat(team,&crate::cup_api::Round{round:self.next_round,cash:ex.accounts[s.id].cash,tick,ticks:self.season_ticks,stake:s.stake,pot:self.purse+self.stakes,win_vs,rival_stakes})
                } else if terms.is_some() && ex.accounts[s.id].plans_cashout {
                    let (stop, play) = self.cashout_options(i, ex);
                    stop > play
                } else if self.championship.is_some() {
                    self.championship_retreat(i, ex)
                } else {
                    let field: Vec<_> = self.alive.iter().map(|&s| self.seats[s].gear).collect();
                    bots::withdraw(s.id, s.gear, &field, self, ex)
                };
                if !retreat {
                    continue;
                }
                self.alive.retain(|&x| x != i);
                self.out.push(i);
                let id = self.seats[i].id;
                let refund = terms.map_or(0, |r| r.refund(self.seats[i].stake, self.next_round));
                self.seats[i].refunded = refund;
                self.stakes -= refund;
                ex.accounts[id].cash += refund;
                ex.accounts[id].stats.prize_cents += refund;
                ex.accounts[id].stats.cashout += refund;
                ledger.withdrawn_stakes += refund;
                ledger.distributed_stakes += refund;
                ex.accounts[id].stats.retreats += 1;
                ledger.retreats += 1;
                let broken = self.seats[i].gear.broken();
                ledger.broken_retirements += u32::from(broken && !self.beast_loot);
                let mut row = json!({"event":"withdraw","tick":tick,"table":self.id,"account":id,"gear":self.seats[i].gear,"broken":broken});
                if terms.is_some() {
                    row["refund_cents"] = json!(refund);
                    row["round"] = json!(self.next_round);
                }
                event(out, row)?;
            }
            if terms.is_some() && self.next_round == 2 {
                if self.alive.len() == 2 {
                    self.next_round += 1;
                    return Ok(());
                }
                self.alive.shuffle(rng);
            }
        }
        let players = std::mem::take(&mut self.alive);
        for pair in players.chunks(2) {
            if pair.len() == 1 {
                self.alive.push(pair[0]);
                continue;
            }
            let (a, b) = (pair[0], pair[1]);
            let (ga, gb) = (self.seats[a].gear, self.seats[b].gear);
            let p = self.seat_odds(a, b);
            let (winner, loser) = if rng.gen_bool(p) { (a, b) } else { (b, a) };
            if let Some(forecasts) = &self.opening_forecast {
                ex.fight_history
                    .observe(forecasts[winner], self.next_round, true);
                ex.fight_history
                    .observe(forecasts[loser], self.next_round, false);
            }
            self.wear(winner, 1, ledger);
            self.wear(loser, 2, ledger);
            let recovered = if self.championship.is_some() {
                0
            } else {
                (self.seats[loser].start_points - self.seats[loser].gear.points()) / 2
            };
            let mut drop_units = 0;
            if self.beast_loot && self.championship.is_none() {
                let taken = std::mem::take(&mut self.seats[loser].cargo);
                for (q, n) in self.seats[winner].cargo.iter_mut().zip(taken) {
                    *q += n;
                }
            }
            if let Loadout::Equipped(g) = self.seats[loser].gear {
                if self.beast_loot && self.championship.is_none() {
                    let base = Gear::new(g.kind).points();
                    let extra = g.kind == Kind::Leopard
                        && self.leopard_drop_chance > 0.
                        && rng.gen_bool(self.leopard_drop_chance);
                    drop_units = 1 + recovered / base + i64::from(extra);
                    self.seats[winner].cargo[g.kind as usize] += drop_units;
                    ledger.produced_units[g.kind as usize] += drop_units;
                    ledger.minted_points[g.kind as usize] += drop_units * base - recovered;
                } else {
                    self.pool[g.kind as usize] += recovered;
                }
                ledger.recovered_points[g.kind as usize] += recovered;
            }
            let lost = &self.seats[loser];
            for loadout in [ga, gb] {
                let key = match loadout {
                    Loadout::Equipped(g) => {
                        ledger.field[g.kind as usize] += 1;
                        Some((g.kind, g.level))
                    }
                    Loadout::Unarmed => None,
                };
                *ledger.public_loadouts.entry(key).or_default() += 1;
            }
            ledger.duels += 1;
            ledger.duels_by_round[(self.next_round - 1) as usize] += 1;
            ledger.eliminations += 1;
            ex.accounts[lost.id].stats.eliminations += 1;
            self.out.push(loser);
            self.alive.push(winner);
            event(
                out,
                json!({"event":"duel","tick":tick,"table":self.id,"round":self.next_round,
                "a":self.seats[a].id,"b":self.seats[b].id,"gear_a":ga,"gear_b":gb,"p_a":p,
                "winner":self.seats[winner].id,"recovered":recovered,"new_base_units":drop_units,"stake_a":self.seats[a].stake,"stake_b":self.seats[b].stake,"wind":self.wind}),
            )?;
        }
        self.next_round += 1;
        Ok(())
    }
    pub fn finish(
        mut self,
        tick: u32,
        ex: &mut Exchange,
        ledger: &mut Ledger,
        rng: &mut impl Rng,
        out: &mut impl Write,
    ) -> Result<()> {
        assert_eq!(self.alive.len(), 1);
        self.out.extend(self.alive);
        self.out.reverse();
        let shares = self.rules.shares();
        let principal = self.seats[self.out[0]].stake;
        let mut cash = split(self.purse + self.stakes - principal, shares);
        cash[0] += principal;
        ledger.base_prizes += self.purse;
        ledger.distributed_stakes += cash.iter().sum::<i64>() - self.purse;
        ledger.champion_principal += principal;
        let materials = self.pool.map(|n| split(n, shares));
        for (rank, &i) in self.out.iter().enumerate() {
            let s = &mut self.seats[i];
            if self.championship.is_some() && rank < 4 {
                let count = self.drop_lots.count(rank);
                for _ in 0..count {
                    let kind = if rng.gen_bool(self.leopard_drop_chance) {
                        Kind::Leopard
                    } else {
                        *KINDS.choose(rng).unwrap()
                    };
                    s.cargo[kind as usize] += 1;
                    ledger.produced_units[kind as usize] += 1;
                    ledger.minted_points[kind as usize] +=
                        self.recipe.points(Asset::Gear(self.recipe.base(kind)));
                }
            }
            let a = &mut ex.accounts[s.id];
            if let Loadout::Equipped(g) = s.gear {
                if g.durability > 0 && !s.permanent {
                    a.add(Asset::Gear(g), 1);
                }
            }
            a.cash += cash[rank];
            a.stats.prize_cents += cash[rank];
            for (k, n) in KINDS.into_iter().zip(s.cargo) {
                if n > 0 {
                    a.add(Asset::Gear(self.recipe.base(k)), n);
                    ledger.extracted_units[k as usize] += n;
                    ledger.drops_by_kind[k as usize] += n as u64;
                    a.stats.drops += n as u64;
                    a.stats.loot_points += n * self.recipe.points(Asset::Gear(self.recipe.base(k)));
                }
            }
            let loot = materials.map(|shares| shares[rank]);
            for (k, n) in KINDS.into_iter().zip(loot) {
                if n > 0 {
                    a.add(Asset::Material(k), n);
                    a.stats.loot_points += n;
                }
            }
            let drop = if rank < 3 && !self.beast_loot {
                let kind =
                    if self.leopard_drop_chance > 0. && rng.gen_bool(self.leopard_drop_chance) {
                        Kind::Leopard
                    } else {
                        *KINDS.choose(rng).unwrap()
                    };
                let gear = Gear::new(kind);
                a.add(Asset::Gear(gear), 1);
                ledger.minted_points[kind as usize] += gear.points();
                ledger.drops_by_kind[kind as usize] += 1;
                a.stats.drops += 1;
                Some(kind)
            } else {
                None
            };
            if rank == 0 {
                a.stats.crowns += 1;
                if s.permanent {
                    if let Loadout::Equipped(g) = s.gear {
                        a.permanent.get_mut(&g).unwrap().crowns += 1;
                    }
                }
            }
            let mut row = json!({"event":"award","tick":tick,"table":self.id,"rank":rank+1,"account":s.id,
                "cash_cents":cash[rank],"stake_cents":s.stake,"permanent":s.permanent,"material":loot,"drop":drop,"base_units":s.cargo,"returned":s.gear,"bound_crown":rank==0});
            if self.championship.and_then(|c| c.cashout).is_some() {
                row["previous_refund_cents"] = json!(s.refunded);
            }
            event(out, row)?;
        }
        Ok(())
    }
}

fn split(total: i64, weights: [i64; 8]) -> [i64; 8] {
    let mut shares = weights.map(|w| total * w / 100);
    shares[0] += total - shares.iter().sum::<i64>();
    shares
}

#[cfg(test)]
mod cashout_tests {
    use super::*;
    use rand::SeedableRng;
    use rand_chacha::ChaCha8Rng;

    fn fixture(stakes: [i64; 8]) -> (Table, Exchange, Ledger) {
        let mut cfg: Config = toml::from_str(include_str!("../scenarios/v15.toml")).unwrap();
        cfg.championship
            .as_mut()
            .unwrap()
            .cashout
            .as_mut()
            .unwrap()
            .refund_percent = [50, 75];
        let gear = cfg.recipe().at_level(cfg.recipe().base(Kind::Lion), 40);
        let mut ex = Exchange::new((0..8).map(|_| Account::new(3_300_000)).collect(), 0, 1);
        ex.recipe = cfg.recipe();
        let entries: Vec<_> = stakes
            .into_iter()
            .enumerate()
            .map(|(id, stake)| {
                ex.accounts[id].plans_cashout = true;
                if id >= 2 {
                    ex.accounts[id]
                        .permanent
                        .insert(gear, BoundRecord::default());
                    (
                        id,
                        Entry {
                            gear: Loadout::Equipped(gear),
                            permanent: true,
                            stake,
                        },
                    )
                } else {
                    (
                        id,
                        Entry {
                            stake,
                            ..Loadout::Unarmed.into()
                        },
                    )
                }
            })
            .collect();
        let mut ledger = Ledger::default();
        let table = Table::open(1, 0, &entries, &mut ex, &cfg, &mut ledger);
        (table, ex, ledger)
    }

    #[test]
    fn two_semifinal_refunds_promote_the_final_pair_and_reconcile_once() {
        let (mut table, mut ex, mut ledger) = fixture([1_600_001, 1_600_001, 0, 0, 0, 0, 0, 0]);
        table.alive = vec![0, 1, 2, 3];
        table.out = vec![4, 5, 6, 7];
        table.next_round = 2;
        let mut rng = ChaCha8Rng::seed_from_u64(17);
        let mut log = Vec::new();
        table
            .advance(2, &mut ex, &mut ledger, &mut rng, &mut log)
            .unwrap();
        assert_eq!(ledger.retreats, 2);
        assert_eq!(ledger.duels, 0);
        assert_eq!(table.stakes, 1_600_002);
        for a in &ex.accounts[..2] {
            assert_eq!(a.cash, 3_300_000 - 1_600_001 + 800_000);
            assert_eq!(a.unlock, 4);
        }
        table
            .advance(3, &mut ex, &mut ledger, &mut rng, &mut log)
            .unwrap();
        table
            .finish(4, &mut ex, &mut ledger, &mut rng, &mut log)
            .unwrap();
        assert_eq!(ledger.duels_by_round, [0, 0, 1]);
        for a in &ex.accounts[..2] {
            assert_eq!(a.stats.prize_cents, 800_000 + 360_000);
        }
        assert_eq!(ledger.withdrawn_stakes, 1_600_000);
        assert_eq!(ledger.distributed_stakes, ledger.staked_cents);
        assert_eq!(
            ex.accounts.iter().map(|a| a.cash).sum::<i64>(),
            8 * 3_300_000 + 800_000
        );
    }

    #[test]
    fn losing_finalist_can_lock_refund_or_risk_it_for_a_crown() {
        for seeks_crown in [false, true] {
            let (mut table, mut ex, mut ledger) = fixture([1_600_003, 0, 200_000, 0, 0, 0, 0, 0]);
            table.alive = vec![0, 2];
            table.out = vec![3, 4, 5, 6, 7, 1];
            table.next_round = 3;
            if seeks_crown {
                table.seats[0].title_value = 2e8;
            }
            let mut rng = ChaCha8Rng::seed_from_u64(99);
            let mut log = Vec::new();
            table
                .advance(3, &mut ex, &mut ledger, &mut rng, &mut log)
                .unwrap();
            let refund = if seeks_crown { 0 } else { 1_200_002 };
            assert_eq!(ex.accounts[0].stats.cashout, refund);
            assert_eq!(ledger.duels, u32::from(seeks_crown));
            table
                .finish(4, &mut ex, &mut ledger, &mut rng, &mut log)
                .unwrap();
            if seeks_crown {
                assert_eq!(ex.accounts[0].stats.crowns, 0);
                assert_eq!(ex.accounts[0].stats.prize_cents, 600_000);
            } else {
                assert_eq!(ex.accounts[0].stats.prize_cents, refund + 300_000);
                assert_eq!(ledger.champion_principal, 200_000);
            }
            assert_eq!(ledger.distributed_stakes, ledger.staked_cents);
        }
    }
}
