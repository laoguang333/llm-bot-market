//! Additional pre-fill measurements for the older acceptance experiments.
//! They have no effect on matching or settlement.
use super::*;

impl AcceptanceFlow {
    #[cold]
    pub(super) fn record_fill(
        &mut self,
        accounts: &[Account],
        population: usize,
        i: usize,
        n: i64,
        why: Reason,
        f: &MakerFill,
    ) {
        let j = usize::from(n < 0);
        let maker = f.account as usize;
        if let Some(test) = &mut self.spillover {
            if i > 0
                && n > 0
                && why != Reason::Margin
                && accounts[i].pos < 0
                && accounts[i].pnl(f.price) < 0.
            {
                test.covered_loss += (-accounts[i].pos).min(f.qty);
            }
            if i > 0 && n < 0 && why != Reason::Margin {
                let k = usize::from(!Spillover::treated(i));
                test.sold[k] += f.qty;
                if why == Reason::Guard {
                    test.guarded[k] += f.qty;
                }
                if accounts[i].pos > 0 && accounts[i].pnl(f.price) < 0. {
                    test.lost[k] += accounts[i].pos.min(f.qty);
                }
            }
        }
        if let Some(desk) = &mut self.makers {
            if maker > desk.retail && maker <= population {
                desk.lots[1 - j] += f.qty;
                if i == 0 && j == 0 {
                    desk.lots[4] += f.qty;
                }
            }
            if i > desk.retail && i <= population {
                desk.lots[2 + j] += f.qty;
            }
            if i > 0
                && i <= desk.retail
                && why != Reason::Margin
                && accounts[i].pos * n < 0
                && accounts[i].pnl(f.price) < 0.
            {
                desk.retail_loss[j] += accounts[i].pos.abs().min(f.qty);
            }
        }
        if let Some(s) = &mut self.support {
            if n < 0 && (1..=population).contains(&maker) && f.price < s.stop {
                let covered = (-accounts[maker].pos).clamp(0, f.qty);
                s.cover_shorts += covered;
                s.open_longs += f.qty - covered;
                if f.id <= s.last_order {
                    s.old_fills += f.qty;
                } else {
                    s.new_fills += f.qty;
                }
            }
        }
        if let Some(r) = &mut self.release {
            let a = &accounts[i];
            if why == Reason::Profit {
                r.profit_orders[j] += f.qty.min(a.pos.abs());
            }
            if i > 0 && n < 0 && a.pos > 0 && a.pnl(f.price) < 0. {
                let closed = a.pos.min(f.qty);
                if a.entered >= r.first_wave && a.avg >= r.third_price as f32 {
                    r.high_loss += closed;
                }
                if r.solvent_at_stop
                    .get(i)
                    .copied()
                    .flatten()
                    .is_some_and(|(entry, cost)| entry == a.entered && (f.price as f32) < cost)
                {
                    r.new_loss += closed;
                    if a.entered >= r.first_wave && a.avg >= r.third_price as f32 {
                        r.high_new_loss += closed;
                    }
                    r.new_sellers.insert(i);
                }
            }
        }
        let seller = if n < 0 { i } else { maker };
        if let Some(episode) = &mut self.episode {
            let buyer = if n > 0 { i } else { maker };
            episode.observe(buyer, n > 0, accounts[buyer].pos, f.qty);
            if n > 0 && seller > 0 {
                episode.passive_short += f.qty - accounts[seller].pos.clamp(0, f.qty);
            }
            if i == 0 {
                episode.whale_notional += f.qty * f.price;
            }
        }
        if seller != 0 && seller <= population {
            let a = &accounts[seller];
            let closing = a.pos.clamp(0, f.qty);
            self.closed_longs += closing;
            if (f.price as f32) > a.avg {
                self.profitable_longs += closing;
            }
        }
        if i > 0 && i <= population && n > 0 && accounts[i].pos <= 0 && accounts[i].pos + f.qty > 0
        {
            self.entrants.insert(i);
        }
    }
}
