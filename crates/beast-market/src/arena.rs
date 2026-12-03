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
    #[serde(skip)]
    pub public_loadouts: crate::use_value::Appearances,
    pub minted_points: [i64; 5],
    pub worn_points: [i64; 5],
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
    pub drops_by_kind: [u32; 5],
    pub audits: u32,
}
struct Seat {
    id: usize,
    gear: Loadout,
    start_points: i64,
}

pub struct Table {
    pub id: u32,
    pub start: u32,
    pub unlock: u32,
    next_round: u32,
    pub purse: i64,
    bonus: f64,
    pub rules: ArenaRules,
    unarmed_base: f64,
    leopard_drop_chance: f64,
    seats: Vec<Seat>,
    alive: Vec<usize>,
    out: Vec<usize>,
    pub pool: [i64; 5],
}

impl Table {
    pub fn open(
        id: u32,
        tick: u32,
        players: &[(usize, Loadout)],
        ex: &mut Exchange,
        cfg: &Config,
        ledger: &mut Ledger,
    ) -> Self {
        assert_eq!(players.len(), 8);
        assert!(ex.treasury >= cfg.table_subsidy());
        let mut seats = Vec::with_capacity(8);
        for &(account, gear) in players {
            if gear == Loadout::Unarmed {
                let a = &ex.accounts[account];
                if a.bag
                    .keys()
                    .any(|asset| matches!(asset, Asset::Gear(g) if a.ready_gear(*g) > 0))
                {
                    ledger.unarmed_with_ready_gear += 1;
                }
            }
            ex.cancel_all(account);
            let a = &mut ex.accounts[account];
            assert!(a.unlock <= tick);
            match gear {
                Loadout::Equipped(g) => {
                    assert!(a.ready_gear(g) > 0);
                    a.add(Asset::Gear(g), -1);
                }
                Loadout::Unarmed => {
                    assert_eq!(cfg.arena_rules, ArenaRules::Open);
                    ledger.unarmed_starts += 1;
                }
            }
            assert!(a.cash >= cfg.entry_fee_cents);
            a.cash -= cfg.entry_fee_cents;
            a.unlock = tick + cfg.lock_ticks;
            a.stats.starts += 1;
            seats.push(Seat {
                id: account,
                gear,
                start_points: gear.points(),
            });
        }
        ledger.entry_fees += cfg.entry_fee_cents * 8;
        if cfg.arena_rules == ArenaRules::Open {
            ledger.minted_cash_cents += cfg.purse_cents;
        } else {
            ex.treasury -= cfg.table_subsidy();
        }
        ledger.tables += 1;
        let featured = cfg.leopard_event(tick);
        Self {
            id,
            start: tick,
            unlock: tick + cfg.lock_ticks,
            next_round: 1,
            rules: cfg.arena_rules,
            unarmed_base: cfg.unarmed_win_chance,
            purse: cfg.purse_cents,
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
            seats,
            alive: (0..8).collect(),
            out: Vec::new(),
            pool: [0; 5],
        }
    }
    pub fn odds(&self, a: Loadout, b: Loadout) -> f64 {
        bout_probability(a, b, self.bonus, self.unarmed_base)
    }
    pub fn inventory(&self, points: &mut [i64; 5]) {
        for s in &self.seats {
            if let Loadout::Equipped(g) = s.gear {
                points[g.kind as usize] += g.points();
            }
        }
        for (total, q) in points.iter_mut().zip(self.pool) {
            *total += q;
        }
    }
    fn wear(&mut self, i: usize, n: u8, ledger: &mut Ledger) {
        let Loadout::Equipped(g) = &mut self.seats[i].gear else {
            return;
        };
        let before = g.points();
        g.durability = g.durability.saturating_sub(n);
        ledger.worn_points[g.kind as usize] += before - g.points();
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
            turns.sort_by_key(|&i| !self.seats[i].gear.broken());
            for i in turns {
                if self.alive.len() == 1 {
                    break;
                }
                let field: Vec<_> = self.alive.iter().map(|&s| self.seats[s].gear).collect();
                let s = &self.seats[i];
                if !bots::withdraw(s.id, s.gear, &field, self, ex) {
                    continue;
                }
                self.alive.retain(|&x| x != i);
                self.out.push(i);
                let id = self.seats[i].id;
                ex.accounts[id].stats.retreats += 1;
                ledger.retreats += 1;
                let broken = self.seats[i].gear.broken();
                ledger.broken_retirements += u32::from(broken);
                event(
                    out,
                    json!({"event":"withdraw","tick":tick,"table":self.id,"account":id,"gear":self.seats[i].gear,"broken":broken}),
                )?;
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
            let p = self.odds(ga, gb);
            let (winner, loser) = if rng.gen_bool(p) { (a, b) } else { (b, a) };
            self.wear(winner, 1, ledger);
            self.wear(loser, 2, ledger);
            let lost = &self.seats[loser];
            let recovered = (lost.start_points - lost.gear.points()) / 2;
            if let Loadout::Equipped(g) = lost.gear {
                self.pool[g.kind as usize] += recovered;
                ledger.recovered_points[g.kind as usize] += recovered;
            }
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
                "winner":self.seats[winner].id,"recovered":recovered}),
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
        let cash = split(self.purse, shares);
        let materials = self.pool.map(|n| split(n, shares));
        for (rank, &i) in self.out.iter().enumerate() {
            let s = &self.seats[i];
            let a = &mut ex.accounts[s.id];
            if let Loadout::Equipped(g) = s.gear {
                if g.durability > 0 {
                    a.add(Asset::Gear(g), 1);
                }
            }
            a.cash += cash[rank];
            a.stats.prize_cents += cash[rank];
            ledger.base_prizes += cash[rank];
            let loot = materials.map(|shares| shares[rank]);
            for (k, n) in KINDS.into_iter().zip(loot) {
                if n > 0 {
                    a.add(Asset::Material(k), n);
                    a.stats.loot_points += n;
                }
            }
            let drop = if rank < 3 {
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
            }
            event(
                out,
                json!({"event":"award","tick":tick,"table":self.id,"rank":rank+1,"account":s.id,
                "cash_cents":cash[rank],"material":loot,"drop":drop,"returned":s.gear,"bound_crown":rank==0}),
            )?;
        }
        Ok(())
    }
}

fn split(total: i64, weights: [i64; 8]) -> [i64; 8] {
    let mut shares = weights.map(|w| total * w / 100);
    shares[0] += total - shares.iter().sum::<i64>();
    shares
}
