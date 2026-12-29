use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 缺口回填的方向
    // 价差放大后，买方抬价补回缺口可能意味着追买仍在持续，卖方降价补回则警惕抛压。
    // 从保守到积极逐档放宽买盘与涨幅门槛，提高单股预算和允许的回吐幅度。
    let r = x.variant;
    let t = x.t;
    s[10] = s[10].max(x.initial).max(x.equity);
    if x.pos == 0 {
        s[8] = 0;
    }
    if x.bid <= 0 || x.ask <= x.bid {
        s[1] = 0;
        s[3] = 0;
        if x.bid > 0 && x.pos > 0 && t < 60 {
            return (-x.pos, x.bid, 0);
        }
        return (0, 0, 0);
    }
    let gap = x.ask - x.bid;
    let recent = s[1] > 0 && t - s[0] <= 5;
    if !recent {
        s[3] = 0;
    }
    if gap >= 2 && ((recent && gap > s[1]) || (!recent && gap >= 3)) {
        s[3] = t + 10;
        s[4] = x.bid;
        s[5] = x.ask;
    }
    s[0] = t;
    s[1] = gap;
    if t < s[3] && gap <= 3 && gap < s[5] - s[4] {
        s[6] = (x.bid - s[4] + x.ask - s[5]).signum();
        s[7] = t + 12;
        s[3] = 0;
    }
    let direction = if t < s[7] { s[6] } else { 0 };
    let rise = x.bid + x.ask - 2 * x.mark;
    let lift = x.buy > 2 * x.sell && x.last >= x.bid;
    let demand = 2 * x.bq >= (5 - r) * x.aq.max(1);
    let pressure = 2 * x.bq >= (9 - r) * x.aq.max(1) && rise >= 9 - r;
    let rebound = direction > 0 && rise >= 6 - r && (demand || (lift && x.bq >= x.aq));
    let weak = x.aq >= 2 * x.bq || x.sell > 2 * x.buy;
    let draw = 100 * (s[10] - x.equity) / s[10].max(1);
    let late = t % 1200 >= 1020;
    if x.pos > 0 {
        s[8] = s[8].max(x.bid);
        let net = x.bid - x.fee - x.basis;
        let stop = net <= -(9 + 2 * r) || rise <= -10;
        let turn = (direction < 0 && rise <= 1 && weak) || (rise <= -4 && weak);
        let trail = s[8] - x.bid >= 7 + 2 * r && rise <= 2;
        let stale = x.held >= 130 + 25 * r && rise < 4 && !demand;
        if t < 60 || late || stop || turn || trail || stale {
            s[9] = t + if net < 0 { 20 } else { 7 };
            return (-x.pos, x.bid, 0);
        }
    }
    if t < 60 || late || t < s[9] || gap > 3 || direction < 0 || x.mark <= 0 {
        return (0, 0, 0);
    }
    if !pressure && !rebound {
        return (0, 0, 0);
    }
    let scale = (100 - 7 * draw).clamp(20, 100);
    let budget = x.equity * (16 + 4 * r) * scale / 10000;
    let unit = x.ask + x.fee.max(1);
    let spare = (x.cash - x.equity * (25 - 7 * r) / 100).max(0);
    let qty = (budget / unit - x.pos).min(spare / unit).min(x.aq);
    if qty > 0 && (x.pos == 0 || (qty >= 4 && x.bid > x.basis + x.fee)) {
        s[9] = t + 8;
        return (qty, x.ask, 0);
    }
    (0, 0, 0)
}
