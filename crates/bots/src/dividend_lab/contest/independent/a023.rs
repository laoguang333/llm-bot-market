use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 承压补队与卖盘耗尽
    // 买一经受卖单后仍补厚，同时卖一被吃薄，才按供需缺口追买。换档视为旧队列失守或新队列抢价。
    // 三档逐步放宽双边确认与止损距离，提高单股预算，降低现金保留比例。
    let v = x.variant;
    let valid = x.bid > 0 && x.ask > x.bid;
    let near = valid && s[1] > 0 && s[2] > s[1] && x.t > s[0] && x.t - s[0] <= 3;
    let old_bid = (s[3] - (s[11] - x.pos).max(0)).max(0);
    let old_ask = (s[4] - (x.pos - s[11]).max(0)).max(0);
    let db = (36 * (x.bq - old_bid) / (x.bq + old_bid + 40)).clamp(-5, 5);
    let da = (36 * (old_ask - x.aq) / (x.aq + old_ask + 40)).clamp(-5, 5);
    let support = if x.bid != s[1] {
        7 * (x.bid - s[1]).signum()
    } else if db > 0 && x.sell > x.buy {
        db + 2
    } else {
        db
    };
    let drain = if x.ask != s[2] {
        7 * (x.ask - s[2]).signum()
    } else if da < 0 && x.buy > x.sell {
        da - 2
    } else {
        da
    };
    s[5] = if near {
        (s[5] * 7 / 8 + support).clamp(-24, 24)
    } else {
        0
    };
    s[6] = if near {
        (s[6] * 7 / 8 + drain).clamp(-24, 24)
    } else {
        0
    };
    let mid = (x.bid + x.ask) * 16;
    s[7] = if near { s[7] + (mid - s[7]) / 16 } else { mid };
    let rise = (mid - s[7]) / 32;
    s[0] = x.t;
    s[1] = x.bid;
    s[2] = x.ask;
    s[3] = x.bq;
    s[4] = x.aq;
    s[11] = x.pos;
    if x.pos == 0 {
        s[8] = 0;
    }
    if valid && x.pos > 0 {
        s[8] = s[8].max(x.bid);
    }
    let force = s[5] + s[6];
    let paired = s[5] >= 3 - v && s[6] >= 3 - v && force >= 11 - 2 * v;
    let thin = x.bq >= (5 - v) * x.aq && x.aq > 0;
    let confirms = (rise >= 2 && x.buy > x.sell) || (rise >= 0 && thin);
    let entry = near && x.t >= 60 && x.t >= s[10] && x.ask - x.bid <= 2 + v && paired && confirms;
    if entry || (near && x.pos > 0 && rise >= 3 && force > 0) {
        s[9] = x.t;
    }
    let reversal = near && force <= -12 && s[5] < 0 && s[6] < 0 && rise <= -2;
    let stop = x.bid > 0 && (x.bid - x.fee <= x.basis - 11 - 4 * v || s[8] - x.bid >= 14 + 4 * v);
    let stale = s[9] == 0 || x.t - s[9] > 115 + 45 * v;
    if x.pos > 0 && (x.t < 60 || x.t < s[10] || reversal || stop || stale) {
        if x.t >= s[10] && x.t >= 60 {
            s[10] = x.t + 24 - 5 * v;
        }
        s[9] = 0;
        if x.bid > 0 {
            return (-x.pos, x.bid, 0);
        }
        return (0, 0, 0);
    }
    if entry {
        let room = x.equity * (24 + 7 * v) / 100 - x.pos * x.ask;
        let spend = x.cash - x.equity * (35 - 12 * v) / 100;
        let qty = (room.min(spend) / (x.ask + x.fee + 1)).min((x.aq + 1) / 2);
        if qty > 0 {
            return (qty, x.ask, 0);
        }
    }
    (0, 0, 0)
}
