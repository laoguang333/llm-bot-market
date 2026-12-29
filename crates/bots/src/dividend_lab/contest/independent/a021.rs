use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 有时限的买盘冲击
    // 紧价差下报价突然领先滚动成交价，可能有一批尚未完成的买单。买一显著厚时提早跟进。
    // 同一批买盘只在开头建仓，后续上涨不重置时钟。三档预算14%、20%、26%，持有84、100、116 tick。
    let r = x.variant;
    let span = 84 + 16 * r;
    let phase = x.t % 1200;
    let book = x.bid > 0 && x.ask > x.bid && x.mark > 0;
    let tight = book && x.ask - x.bid <= 2 && x.aq > 0;
    let gap = x.bid + x.ask - 2 * x.mark;
    let pressure = tight && x.bq > 5 * x.aq;
    let hurdle = 20 - 2 * r;
    let signal = tight && (gap >= hurdle || (pressure && gap >= hurdle - 6));
    if s[0] == 0 && x.pos > 0 {
        s[0] = 2;
    }
    if s[0] == 1 {
        let reverse = book && gap <= -12;
        let loss = x.pos > 0 && book && x.bid + x.ask <= 2 * x.basis - 36;
        let timeout = x.t - s[2] >= span || phase >= 1065;
        let missed = x.pos == 0 && x.t - s[2] > 16;
        if reverse || loss || timeout || missed {
            s[0] = 2;
            s[1] = x.t + 22;
        }
    }
    if s[0] == 2 {
        if x.pos > 0 {
            if x.bid <= 0 || x.bq <= 0 {
                return (0, 0, 0);
            }
            let lots = x.pos.min(x.bq);
            return (-lots, x.bid.max(x.mark - x.mark / 14), 0);
        }
        s[0] = 0;
    }
    if s[0] == 0 && signal && x.t >= s[1] && phase >= 16 && phase + span < 1065 {
        s[0] = 1;
        s[2] = x.t;
        s[3] = x.initial / 100 * (14 + 6 * r) / (x.ask + x.fee.max(1));
    }
    if s[0] == 1 && x.t - s[2] <= 16 && x.pos < s[3] && tight {
        let follow = gap >= hurdle - 4 && x.buy > x.sell && x.bq >= x.aq;
        if signal || follow {
            let room = x.cash / (x.ask + x.fee.max(1));
            let clip = (x.aq * (5 + r) / 10).max(1);
            let lots = (s[3] - x.pos).min(clip).min(room);
            if lots > 0 {
                return (lots, x.ask, 0);
            }
        }
    }
    (0, 0, 0)
}
