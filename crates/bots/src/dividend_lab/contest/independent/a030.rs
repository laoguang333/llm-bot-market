use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 买一回补，浮盈后再接一笔
    // 卖盘试探未能压低买价，且主动买盘接手才入场。浮盈覆盖费用后只在再次守住或强买盘创新高时加仓。
    // 三档依次增加首笔和总仓位，扩大盈利后的移动止损距离。加仓仍保留原支撑和最高买价。
    let v = x.variant;
    let idle = (0, 0, 0);
    if x.bid <= 0 {
        return idle;
    }
    let gap = x.t + 1 - s[0];
    let up = x.bid > s[1];
    let down = x.bid < s[1];
    let lifted = x.ask > s[2] || (x.ask == s[2] && x.aq < s[3]);
    let support = 2 * x.bq + x.b2;
    let supply = 2 * x.aq + x.a2;
    let spread = x.ask - x.bid;
    let edge = x.bid - x.mark;
    s[0] = x.t + 1;
    s[1] = x.bid;
    s[2] = x.ask;
    s[3] = x.aq;
    if x.pos > 0 {
        s[10] = s[10].max(x.bid);
        let weak = x.sell > x.buy && supply > support && down;
        let slip = x.bid < s[8] - 2 || x.bid <= x.basis - 8 || edge <= -3;
        let stalled = x.held >= 36 && edge < 2 && x.buy <= x.sell;
        let trail = if s[10] >= s[12] + 7 { 10 + 2 * v } else { 8 };
        if s[9] == 0 || slip || stalled || s[10] - x.bid >= trail || (weak && edge <= 1) {
            s[9] = 0;
            s[4] = 0;
            s[11] = x.t + 7;
            return (-x.pos.min(x.bq), x.bid, 0);
        }
        if s[9] >= 2 {
            return idle;
        }
    } else {
        s[9] = 0;
    }
    if gap > 6 || x.t > s[5] || x.bid < s[4] - 1 || x.bid > s[4] + 6 {
        s[4] = 0;
    }
    if spread < 1 || spread > 3 || x.t < 50 || x.t < s[11] {
        return idle;
    }
    if x.sell > x.buy && edge >= -4 && edge <= 7 {
        if s[4] == 0 || x.bid > s[4] {
            s[4] = x.bid;
            s[5] = x.t + 16;
            s[6] = x.bq;
        }
        s[6] = s[6].min(x.bq);
        return idle;
    }
    if down || edge < 0 || edge > 11 || x.buy * 10 <= x.sell * 11 {
        return idle;
    }
    if support * 10 < supply * 9 || x.ask > x.vwap + 6 {
        return idle;
    }
    if !up && !lifted && x.buy < x.sell * 2 {
        return idle;
    }
    let defended = s[4] > 0 && (x.bid > s[4] || (x.bid == s[4] && x.bq > s[6] + s[6] / 10));
    let push = x.pos > 0
        && gap <= 4
        && up
        && x.bid == s[10]
        && edge >= 4
        && spread <= 2
        && x.buy > x.sell * 2
        && support * 4 >= supply * 5;
    if !defended && !push {
        return idle;
    }
    if x.pos > 0 && (x.held < 6 || x.bid - x.basis - x.fee < 5 || edge < 2) {
        return idle;
    }
    let weight = if x.pos == 0 { 19 + 5 * v } else { 30 + 7 * v };
    let target = x.equity.min(x.initial) * weight / 100 / x.ask;
    let slice = (x.aq * (6 + v) + 5) / 10;
    let qty = (target - x.pos)
        .min(slice)
        .min(155 + v * 40)
        .min(x.cash / (x.ask + x.fee.max(1)));
    if qty <= 0 {
        return idle;
    }
    if x.pos == 0 {
        s[8] = s[4];
        s[10] = x.bid;
        s[12] = x.ask;
    }
    s[4] = 0;
    s[9] = s[9] + 1;
    return (qty, x.ask, 0);
}
