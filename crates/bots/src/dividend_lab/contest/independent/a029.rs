use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 双向累积和追踪持续需求
    // 分散买家陆续进场会让中价连续上移。扣掉时间漂移后，累积上移确认才接货，反向变点先退出。
    // 从稳健到积极，入场门槛递减，单股预算、容许回吐与信号有效期递增。
    let v = x.variant;
    let trigger = 80 - 14 * v;
    let horizon = 125 + 35 * v;
    s[7] = s[7].max(x.initial).max(x.equity);
    if x.bid <= 0 {
        return (0, 0, 0);
    }
    let spread = x.ask - x.bid;
    let quoted = spread > 0 && spread <= 5;
    let mut confirmed = false;
    if quoted {
        let mid = (x.bid + x.ask) * 5;
        let gap = (x.t - s[1]).max(1);
        let fresh = s[0] == 0 || gap > 30;
        if fresh {
            s[2] = 0;
            s[3] = 0;
        }
        let before = s[2];
        let move10 = if fresh {
            (mid - 10 * x.mark).clamp(-75, 75)
        } else {
            (mid - s[0]).clamp(-95, 95)
        };
        let drift = if fresh { 10 } else { 2 * gap };
        s[2] = (s[2] + move10 - drift).clamp(0, 135);
        s[3] = (s[3] - move10 - drift).clamp(0, 135);
        s[0] = mid;
        s[1] = x.t;
        confirmed = before >= trigger / 2
            && s[2] >= trigger
            && s[3] < 25
            && spread <= 3
            && mid >= 10 * x.mark + 15
            && (x.buy > 0 || x.bq >= x.aq);
    }
    if x.pos == 0 {
        s[5] = 0;
    }
    if quoted && x.pos > 0 {
        s[5] = s[5].max(x.bid);
    }
    let reversal = quoted && s[3] >= 50 + 10 * v;
    let stopped = x.pos > 0 && (x.bid + 12 + 3 * v <= s[5] || x.bid + 10 + 3 * v <= x.basis);
    if s[4] > 0 && (reversal || stopped) {
        s[4] = 0;
        s[2] = 0;
        s[6] = x.t + 14;
    }
    if s[4] < x.t {
        s[4] = 0;
    }
    if confirmed && x.t >= 35 && x.t >= s[6] {
        if s[4] == 0 {
            let budget = x.equity * (19 + 6 * v) / 100;
            s[8] = budget / (x.ask + x.fee.max(1));
        }
        s[4] = x.t + horizon;
    }
    let scale = if x.equity * 100 < s[7] * 88 {
        35
    } else if x.equity * 100 < s[7] * 94 {
        65
    } else {
        100
    };
    let target = if s[4] > 0 { s[8] * scale / 100 } else { 0 };
    if x.pos > target {
        let sell = (x.pos - target).min(x.bq.max(1));
        return (-sell, x.bid, 0);
    }
    if confirmed && target > x.pos {
        let affordable = x.cash / (x.ask + x.fee.max(1));
        let buy = (target - x.pos).min(affordable).min((x.aq * 2 / 3).max(1));
        if buy > 0 {
            return (buy, x.ask, 0);
        }
    }
    (0, 0, 0)
}
