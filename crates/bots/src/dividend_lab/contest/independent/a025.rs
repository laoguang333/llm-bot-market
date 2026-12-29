use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 收口箱沿突破
    // 均价在窄区间停留后，若买一和成交共同抬升，持续换仓的买方可能尚未买足。
    // 三档从严到宽降低突破门槛，增加单股预算和允许的峰值回撤。只在突破初段补仓。
    let v = x.variant;
    let jump = 4 + 2 * x.fee - v;
    let trail = 10 + 3 * v;
    let fresh = s[0] == 0 || x.t + 1 - s[0] > 32;
    if fresh {
        s[1] = x.mark;
        s[2] = x.mark;
        s[3] = x.t;
    }
    // 每六 tick 将旧边界向内收一分，先记住前一刻的箱沿，再纳入当前均价。
    let decay = if fresh { 0 } else { x.t / 6 - (s[0] - 1) / 6 };
    let roof = s[2];
    let width = roof - s[1];
    s[0] = x.t + 1;
    s[1] = (s[1] + decay).min(x.mark);
    s[2] = (s[2] - decay).max(x.mark);
    if x.bid <= 0 || x.mark <= 0 {
        return (0, 0, 0);
    }
    let tight = x.ask > x.bid && x.ask - x.bid <= 2;
    let lifted = x.last >= x.bid - 2 && (x.buy > x.sell || x.vwap >= x.mark + 2);
    let launch = x.t - s[3] >= 5
        && width <= 7 + v
        && x.bid - roof.max(x.mark) >= jump + width / 3
        && tight
        && lifted;
    if s[4] == 0 && x.t >= s[7] && launch {
        s[4] = x.t + 1;
        s[5] = x.bid;
        s[6] = x.t;
        s[8] = roof;
    }
    if s[4] > 0 {
        if x.bid > s[5] {
            s[5] = x.bid;
            s[6] = x.t;
        }
        let elapsed = x.t + 1 - s[4];
        let reverse = x.bid + 5 <= x.mark && x.sell > x.buy;
        if x.bid + trail <= s[5]
            || x.bid + 3 <= s[8]
            || reverse
            || x.t - s[6] >= 65
            || (elapsed > 14 && x.pos == 0)
        {
            s[4] = 0;
            s[7] = x.t + 12;
        } else {
            if elapsed <= 14 && tight && x.bid >= s[5] - 2 && x.bid >= x.mark + 2 {
                let target = (x.equity / 100) * (16 + 6 * v) / x.ask;
                let room = x.cash / (x.ask + x.fee + 1);
                let qty = (target - x.pos).min(room).min(x.aq).min(75);
                if qty > 0 {
                    return (qty, x.ask, 0);
                }
            }
            return (0, 0, 0);
        }
    }
    if x.pos > 0 {
        return (-x.pos, (x.bid - 1).max(1), 0);
    }
    (0, 0, 0)
}
