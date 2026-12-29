use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 深跌后买盘回升
    // 抛压消退后，买一抬高并超过滚动市价，可能预示持续回补。记录低点，限制追高。
    // 三档逐渐放宽跌幅要求，提高单股仓位上限，允许更大回撤和更长恢复时间。
    let v = x.variant;
    let depth = 44 - 8 * v;
    let spread = x.ask - x.bid;
    let quoted = x.bid > 0 && spread > 0 && spread <= 3;
    let mid = x.bid + spread / 2;
    let deep = x.h300.age >= 300 && x.h300.age <= 480 && x.h300.delta * 300 <= -depth * x.h300.age;
    let sharp = x.h90.age >= 90 && x.h90.age <= 155 && x.h90.delta * 90 <= -(depth - 7) * x.h90.age;
    let plunge =
        x.h30.age >= 30 && x.h30.age <= 55 && x.h30.delta * 30 <= -(depth - 12) * x.h30.age;
    // s[0] 为观察截止时刻，s[1] 为观察到的最低中价，s[2] 为止损后可再买时刻。
    if x.t > s[0] {
        s[1] = 0;
    }
    if quoted && x.t >= s[2] && (deep || sharp || plunge) {
        s[0] = x.t + 52;
        if s[1] == 0 {
            s[1] = mid;
        }
    }
    if quoted && s[1] > 0 {
        s[1] = s[1].min(mid);
    }
    // s[3] 记录入场后的最高买一。零值表示清理初始库存或继续未完成的退出。
    if x.pos == 0 {
        s[3] = 0;
    }
    if x.bid <= 0 {
        return (0, 0, 0);
    }
    let lead = x.bid - x.mark;
    if x.pos > 0 {
        if s[3] == 0 {
            return (-x.pos, x.bid, 0);
        }
        s[3] = s[3].max(x.bid);
        let trail = if s[3] >= x.basis + 15 {
            7 + 2 * v
        } else {
            11 + 3 * v
        };
        let reverse = lead <= -3 || s[3] - x.bid >= trail;
        let stalled = x.held >= 46 + 14 * v && lead <= 1;
        if reverse || stalled || x.bid <= x.basis - 9 - 3 * v {
            s[0] = 0;
            s[1] = 0;
            s[2] = x.t + 36;
            s[3] = 0;
            return (-x.pos, x.bid, 0);
        }
    }
    if !quoted || s[1] == 0 || x.t < s[2] {
        return (0, 0, 0);
    }
    let rebound = mid - s[1];
    let turning = mid - x.mark >= 4 && lead >= 3 && rebound >= 4;
    let support = x.buy > x.sell || x.last >= x.mark + 2 || x.bq >= x.aq;
    if !turning || !support || rebound > 22 + 4 * v {
        return (0, 0, 0);
    }
    if x.pos > 0 && (x.held > 18 || x.ask < x.basis - x.fee) {
        return (0, 0, 0);
    }
    let cost = x.ask + x.fee + 1;
    let target = x.equity.max(0) * (22 + 10 * v) / 100 / cost;
    let qty = (target - x.pos).min(x.cash / cost).min((x.aq + 1) / 2);
    if qty <= 0 {
        return (0, 0, 0);
    }
    s[3] = s[3].max(x.bid);
    return (qty, x.ask, 0);
}
