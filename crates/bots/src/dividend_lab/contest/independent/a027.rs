use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 逆流承接
    // 主动卖出占优但买盘厚、报价与成交均价仍守住，先试买。中价拉开与市价的距离后加仓。
    // 买入推不动且卖盘重时反向处理。三档依次降低确认门槛、增加仓位、放宽移动止损。
    let risk = x.variant;
    let fee = x.fee.max(1);
    if x.bid <= 0 || x.ask <= x.bid || x.mark <= 0 {
        s[0] = 0;
        s[3] = 0;
        return (0, 0, 0);
    }
    let mid = (x.bid + x.ask) / 2;
    let edge = mid - x.mark;
    let elapsed = x.t + 1 - s[0];
    let near = s[0] > 0 && elapsed > 0 && elapsed <= 9;
    let step = if near { mid - s[1] } else { 0 };
    let changed = x.buy != s[6] || x.sell != s[7] || x.vwap != s[2];
    let deep = 3 * x.bq + x.b2;
    let offer = 3 * x.aq + x.a2;
    let support = x.bq >= 3 * x.aq && deep >= 2 * offer;
    let ceiling = x.aq >= 3 * x.bq && offer >= 2 * deep;
    let tested = near && changed && x.vwap > 0 && x.ask - x.bid <= 3;
    let floor =
        tested && support && x.sell > x.buy && step >= 0 && mid >= x.vwap && x.vwap >= s[2] - 1;
    let roof =
        tested && ceiling && x.buy > x.sell && step <= 0 && mid <= x.vwap && x.vwap <= s[2] + 1;
    let memory = if near {
        s[3].signum() * (s[3].abs() - elapsed).max(0)
    } else {
        0
    };
    s[3] = if floor {
        8
    } else if roof {
        -8
    } else if step * memory.signum() <= -2 {
        0
    } else {
        memory
    };
    s[0] = x.t + 1;
    s[1] = mid;
    s[2] = x.vwap;
    s[6] = x.buy;
    s[7] = x.sell;
    s[4] = if x.pos == 0 { x.bid } else { s[4].max(x.bid) };
    let retreat = s[4] - x.bid;
    let fading = s[3] < 0 || (ceiling && step < 0);
    let strong = edge >= 9 - risk && step >= -1 && deep * 2 >= offer;
    let opening = x.t < 55 && edge < 5;
    let failed = edge <= -3 || (fading && (edge <= 2 || retreat >= 3));
    let stop = retreat >= 6 + 2 * risk || (x.bid + 8 < x.basis && edge <= 0);
    let drift = x.held >= 45 && edge <= 0 && s[3] <= 0;
    if x.pos > 0 && (opening || failed || stop || drift) {
        s[5] = x.t + 9;
        return (-x.pos.min(x.bq.max(1)), x.bid, 0);
    }
    if opening || fading || x.ask - x.bid > 3 || (x.t < s[5] && strong == false) {
        return (0, 0, 0);
    }
    let probe = s[3] > 0 && edge >= 2 - risk && deep >= offer && step >= 0;
    let lift = edge >= 6 - risk && step >= 0 && (deep >= offer || x.buy > 2 * x.sell);
    if probe == false && lift == false && strong == false {
        return (0, 0, 0);
    }
    let weight = if strong || (lift && s[3] > 0) {
        15 + 3 * risk
    } else if lift {
        10 + 2 * risk
    } else {
        5 + risk
    };
    let target = x.equity.max(0) / 100 * weight / (x.ask + fee);
    let room = (target - x.pos).min(x.cash / (x.ask + fee));
    if room < (target / 6).max(1) {
        return (0, 0, 0);
    }
    (room.min((x.aq / 2).max(1)), x.ask, 0)
}
