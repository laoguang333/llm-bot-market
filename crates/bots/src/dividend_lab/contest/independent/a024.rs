use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 扫单回声
    // 首波净主动买量只记录冲击价。买一和成交均价守住它，再有买量爆发才试仓。
    // 用净买量样本及波次间隔比较强弱，间隔缩短且强度增加才大幅加仓。
    // 三档逐步放宽波次间隔和强度要求，单股预算24%、30%、36%。
    if x.bid <= 0 {
        return (0, 0, 0);
    }
    let v = x.variant;
    let lift = x.bid - x.mark;
    let net = (x.buy - x.sell).clamp(-300, 300);
    let first = s[8] == 0;
    s[8] = 1;
    if x.pos == 0 {
        s[0] = 0;
        s[7] = 0;
    } else {
        if x.bid > s[0] {
            s[0] = x.bid;
            s[1] = x.t;
        }
        let draw = s[0] - x.bid;
        let counter = net <= -3 && x.sell > x.buy + x.buy / 2 && draw >= 4 && lift <= 1;
        let stop = draw >= 9 + 2 * v || x.basis - x.bid >= 11 + 2 * v || lift <= -5;
        let stale = x.t - s[1] >= 42 + 7 * v && lift <= 1;
        if x.t < 40 || (first && lift < 3) || x.t < s[2] || counter || stop || stale {
            s[2] = x.t + 11;
            s[3] = 0;
            return (-x.pos, (x.bid - 2).max(1), 0);
        }
    }
    let gap = x.t - s[4];
    if gap > 14 + 3 * v || x.bid < s[3] - 4 || (net < -4 && lift <= 0) {
        s[3] = 0;
    }
    if x.t < 40 || x.t < s[2] || x.mark <= 0 || x.ask <= x.bid || x.ask - x.bid > 3 || x.aq <= 0 {
        return (0, 0, 0);
    }
    if net < 3 || x.buy < x.sell + x.sell / 2 || x.last < x.bid || x.last < x.high - 1 {
        return (0, 0, 0);
    }
    // 排除仍含自己上次扫入价格的成交窗口。
    if s[7] > 0 && x.low <= s[7] {
        return (0, 0, 0);
    }
    if s[3] == 0 {
        s[3] = x.last;
        s[4] = x.t;
        s[5] = net;
        s[6] = 10;
        return (0, 0, 0);
    }
    if gap < 3 || x.last < s[3] + 2 || x.bid < s[3] || x.vwap < s[3] {
        return (0, 0, 0);
    }
    let steady = net * s[6] * (4 + v) >= s[5] * gap * 3;
    let faster = gap < s[6] && net * s[6] * 4 >= s[5] * gap * 5;
    s[3] = x.last;
    s[4] = x.t;
    s[5] = net;
    s[6] = gap;
    if steady == false || lift < 5 - v || (x.pos > 0 && x.bid < x.basis) {
        return (0, 0, 0);
    }
    let press = faster && x.pos > 0 && lift >= 6;
    let limit = if press { x.ask + 1 } else { x.ask };
    let depth = if press { x.aq + x.a2 / 2 } else { x.aq };
    let cost = limit + x.fee.max(1) + 1;
    let cap = (x.equity.max(0) / 100) * (24 + 6 * v) / cost;
    let clip = if press { (cap + 1) / 2 } else { (cap + 2) / 3 };
    let qty = (cap - x.pos).min(clip).min(depth).min(x.cash / cost);
    if qty <= 0 {
        return (0, 0, 0);
    }
    s[7] = limit;
    (qty, limit, 0)
}
