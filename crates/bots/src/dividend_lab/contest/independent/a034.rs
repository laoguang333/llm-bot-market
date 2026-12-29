use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 起涨段的买盘接力
    // 近期涨幅尚小时允许先跟一笔小买盘，区间外要求净主动买入金额较大或连续流入，强反卖暂停。
    // 三档单股上限为净值的三至七成，逐档降低接力金额门槛和反卖后的等待时间。
    let v = x.variant;
    let spread = x.ask - x.bid;
    let quoted = x.bid > 0 && spread > 0;
    let lead = if quoted {
        (x.bid + x.ask) / 2 - x.mark
    } else {
        0
    };
    let flow = (x.buy - x.sell) * x.vwap;
    let changed = flow != s[0] || x.last != s[1];
    let linked = s[2] > 0 && x.t + 1 - s[2] <= 10;
    let relay = linked && changed && flow > 0 && s[0] > 0 && flow + s[0] >= 18000 - 6000 * v;
    let counter = changed && flow <= -16000 && x.sell >= 2 * x.buy;
    s[0] = flow;
    s[1] = x.last;
    if counter {
        s[2] = 0;
        s[3] = x.t + 6 - 2 * v;
    } else if changed && flow > 0 {
        s[2] = x.t + 1;
    }
    let known = x.h90.age > 0 && x.h90.age <= 195;
    let rise = if known { x.h90.delta } else { x.h30.delta };
    let early = known && rise >= -1 && rise <= 6 && lead >= 4;
    let pressure = relay || flow >= 28000 - 8000 * v;
    if x.pos > 0 {
        if x.bid <= 0 {
            return (0, 0, 0);
        }
        s[4] = s[4].max(x.bid);
        let net = x.bid - (x.bid + 4999) / 5000 - x.basis;
        let retreat = s[4] - x.bid;
        let failed = net <= -12 || retreat >= 12 || (counter && (lead <= 0 || retreat >= 5));
        let mature = rise >= 12 && (flow <= 0 || lead < 3 || rise >= 21);
        let fading = (x.held >= 36 && lead <= 0 && flow <= 0) || (x.held >= 68 && lead < 3);
        // 初始库存和部分退出后的剩余股数均优先变现。
        if s[5] == 0 || failed || mature || fading || x.held >= 115 {
            s[5] = 0;
            s[6] = x.t + 7;
            return (-x.pos.min(x.bq.max(1)), x.bid, 0);
        }
        if x.held > 7 || x.ask > x.basis + 2 || flow <= 0 {
            return (0, 0, 0);
        }
    } else {
        s[4] = 0;
        s[5] = 1;
    }
    if !quoted || spread > 3 || x.t < s[3].max(s[6]) {
        return (0, 0, 0);
    }
    let first = early && (flow > 0 || (linked && flow >= -4000));
    let follow = pressure && rise >= -14 && rise <= 9 && (known || x.h30.age > 0);
    let lifting = lead >= 4 || (lead == 3 && relay && rise <= 6);
    if first || (follow && lifting && x.last >= x.bid - 2) {
        let unit = x.ask + (x.ask + 4999) / 5000;
        let target = (x.equity / 10) * (3 + 2 * v) / unit;
        let size = (target - x.pos).min(x.cash / unit).min(x.aq);
        if size > 0 {
            return (size, x.ask, 0);
        }
    }
    (0, 0, 0)
}
