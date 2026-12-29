use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 双段成交阶梯
    // 持续扫货会让成交均价与可卖价一起抬升。两段均须上行，且途中回落不能吃掉太多涨幅。
    // 从稳健到进取逐档放宽信号与回撤限制，单股预算由净值的28%升到48%。
    let k = x.variant;
    if x.pos == 0 {
        s[7] = 0;
        s[8] = 0;
    }
    if x.bid <= 0 || x.bid * 10 < x.mark * 9 {
        return (0, 0, 0);
    }
    if x.pos > 0 && s[7] <= 0 {
        return (-x.pos, x.bid, 0);
    }
    let p = if x.vwap > 0 {
        x.bid.min(x.vwap)
    } else {
        x.bid.min(x.last)
    };
    let spread = x.ask - x.bid;
    if s[2] == 0 || x.t - s[0] > 10 || p <= 0 {
        s[1] = x.t;
        s[2] = p;
        s[3] = 0;
        s[4] = p;
        s[5] = 0;
        s[6] = 0;
    }
    s[0] = x.t;
    s[5] += (s[4] - p).max(0);
    s[4] = p;
    let age = x.t - s[1];
    let leg = p - s[2];
    let rise = p - s[3];
    let clean = (s[5] + s[6]) * (4 - k) <= rise;
    let wave = s[3] > 0
        && age >= 4
        && s[2] - s[3] >= 4 - k
        && leg >= 4 - k
        && rise >= 15 - 2 * k
        && clean
        && x.vwap > 0;
    let fade = s[3] > 0 && rise <= -6 - 2 * k && leg < 0;
    if age >= 12 {
        s[3] = s[2];
        s[2] = p;
        s[1] = x.t;
        s[6] = s[5];
        s[5] = 0;
    }
    if x.pos > 0 {
        s[8] = s[8].max(p);
        if wave {
            s[9] = x.t;
        }
        let trail = if s[8] >= x.basis + 18 {
            10 + 3 * k
        } else {
            15 + 3 * k
        };
        if fade || s[8] - x.bid >= trail || x.t - s[9] >= 90 + 20 * k {
            s[7] = -1;
            s[10] = x.t + 18;
            return (-x.pos, x.bid, 0);
        }
    }
    if x.t < 60
        || x.t < s[10]
        || !wave
        || spread < 1
        || spread > 2 + k
        || x.ask - p > 6 + k
        || x.aq <= 0
    {
        return (0, 0, 0);
    }
    if x.pos == 0 {
        s[7] = (x.equity / 100) * (28 + 10 * k) / (x.ask + x.fee);
        s[8] = x.ask;
        s[9] = x.t;
    }
    let qty = (s[7] - x.pos).min(x.aq).min(x.cash / (x.ask + x.fee));
    if qty > 0 {
        return (qty, x.ask, 0);
    }
    (0, 0, 0)
}
