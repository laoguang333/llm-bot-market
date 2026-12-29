use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 五股接棒
    // 前段落后的股票在短窗升至前二，盘口先于成交均价抬高时，买盘可能刚切换过来。
    // 三档依次放宽接棒条件，单股预算从净值的两成升至三成四，回撤容忍度随之增加。
    let v = x.variant;
    let book = x.bid > 0 && x.ask > x.bid;
    let gap2 = x.ask + x.bid - 2 * x.mark;
    let fresh = x.h30.age >= 30 && x.h30.age <= 75 && x.h90.age >= 90 && x.h90.age <= 170;
    let edge = x.h30.bps - x.h30.basket;
    let lift = x.h30.rank <= 2 && edge >= 9 - 3 * v && x.h30.delta >= 1;
    let turn = x.h30.rank < x.h90.rank || x.h30.delta > x.h90.delta + 1;
    let early = x.h90.delta >= -1 - v && x.h90.delta <= 5 + v;
    if x.pos > 0 {
        // 首次见到的库存和触发退出后尚未成交的尾仓都优先清理。
        if s[0] == 0 {
            s[0] = 2;
        }
        if x.bid <= 0 || x.bq <= 0 {
            return (0, 0, 0);
        }
        let net = x.bid - x.fee - x.basis;
        s[1] = s[1].max(x.bid);
        let pull = s[1] - x.bid;
        let lost = x.h30.age > 0 && x.h30.age <= 85 && x.h30.rank >= 4 && edge < 0;
        let weak = book && gap2 <= -4 && (lost || x.sell > x.buy);
        let trail = s[1] - x.basis - x.fee >= 7 && pull >= 4 + v;
        let late = x.h90.age > 0 && x.h90.age <= 170 && x.h90.delta >= 12;
        let harvest = net >= 5 && ((late && gap2 <= 3) || (lost && x.held >= 25));
        let stale = x.held >= 85 + 15 * v || (x.held >= 44 && net <= 0 && gap2 <= 0);
        if net <= -10 - 2 * v || trail || harvest || stale || (weak && x.held >= 12) {
            s[0] = 2;
        }
        if s[0] == 2 {
            s[2] = x.t + 28 - 4 * v;
            return (-x.pos.min(x.bq), x.bid, 0);
        }
        return (0, 0, 0);
    }
    s[0] = 0;
    s[1] = 0;
    if x.t < s[2] || !book || !fresh || !lift || !early || x.ask - x.bid > 3 {
        return (0, 0, 0);
    }
    let impulse = gap2 >= 8 && (turn || (v >= 1 && x.h30.rank == 1) || v == 2);
    let rotation = turn && x.h30.rank == 1 && x.buy > x.sell && gap2 >= 8 - v;
    if impulse || rotation {
        let weight = if turn { 20 + 7 * v } else { 12 + 5 * v };
        let budget = (x.equity / 100 * weight).min(x.cash);
        let qty = (budget / (x.ask + x.fee + 1)).min(x.aq);
        if qty > 0 {
            s[0] = 1;
            s[1] = x.bid;
            return (qty, x.ask, 0);
        }
    }
    return (0, 0, 0);
}
