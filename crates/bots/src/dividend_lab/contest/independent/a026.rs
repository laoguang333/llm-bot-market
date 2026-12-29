use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // A26 两档涨势的影子成交
    // 分红需求可能分批到场。分开学习急涨和有买盘支持的缓涨，在未入场时也记录约80拍后的可卖净价。
    // 三档依次降低预期净利门槛，扩大单股预算和容许的峰值回吐。
    if x.bid <= 0 {
        return (0, 0, 0);
    }
    let mid = if x.ask > 0 {
        (x.ask + x.bid + 1) / 2
    } else {
        x.bid
    };
    if s[1] == 0 {
        s[0] = x.t;
        s[1] = mid;
        s[2] = x.mark;
        s[3] = x.t - 15;
        s[8] = 15 * 8;
        s[11] = 5 * 8;
        if x.pos > 0 {
            s[12] = 1;
        }
    }
    if x.t - s[0] >= 15 {
        s[2] = s[1];
        s[3] = s[0];
        s[0] = x.t;
        s[1] = mid;
    }
    let span = x.t - s[3];
    let rise = if span > 42 {
        2 * (mid - x.mark)
    } else {
        (mid - s[2]) * 27 / span.max(16)
    };
    let proceeds = x.bid - (x.bid + 4999) / 5000;
    if s[7] > 0 && x.t - s[6] >= 80 {
        if x.t - s[6] <= 155 {
            s[8] += (proceeds - s[7]).clamp(-60, 60) - s[8] / 8;
        }
        s[7] = 0;
    }
    if s[10] > 0 && x.t - s[9] >= 80 {
        if x.t - s[9] <= 155 {
            s[11] += (proceeds - s[10]).clamp(-60, 60) - s[11] / 8;
        }
        s[10] = 0;
    }
    let cost = x.ask + (x.ask + 4999) / 5000;
    let demand = x.buy > x.sell || 2 * x.bq + x.b2 > 3 * x.aq + x.a2;
    let fast = rise >= 12;
    let setup =
        x.ask > x.bid && x.ask - x.bid <= 3 && mid > x.mark && (fast || (rise >= 5 && demand));
    if setup && fast && s[7] == 0 {
        s[6] = x.t;
        s[7] = cost;
    }
    if setup && rise < 12 && s[10] == 0 {
        s[9] = x.t;
        s[10] = cost;
    }
    let edge = if fast { s[8] } else { s[11] };
    if x.pos > 0 {
        s[4] = s[4].max(x.bid);
        let retreat = s[4] - x.bid;
        let stale = x.held >= 95 && rise <= 1 && retreat >= 5;
        if rise <= -7 || retreat >= 12 + 4 * x.variant || proceeds <= x.basis - 13 || stale {
            s[12] = 1;
        }
        if s[12] > 0 {
            s[5] = x.t + 16;
            return (-x.pos, x.bid, 0);
        }
    } else {
        s[4] = 0;
        s[12] = 0;
    }
    if setup == false || x.t < s[5] || edge < (5 - 2 * x.variant) * 8 {
        return (0, 0, 0);
    }
    let budget = x.equity.max(0) * (22 + 9 * x.variant) / 100;
    let weight = if fast {
        (78 + edge / 4).min(110)
    } else {
        (40 + edge / 3).min(85)
    };
    let target = budget * weight / 100 / cost.max(1);
    let qty = (target - x.pos)
        .min(x.cash / cost.max(1))
        .min((x.aq * 2 / 3).max(1));
    if qty >= (target / 12).max(1) {
        return (qty, x.ask, 0);
    }
    (0, 0, 0)
}
