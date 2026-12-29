use super::super::desk::View;

pub(super) fn decide(x: &View, s: &mut [i64; 16]) -> (i64, i64, i64) {
    // 横盘初抬，分批出货
    // 横盘后中价第一次领先滚动市价，可能是一轮持续买入的开端。用带时间戳的旧报价排除追高，缺席时不补造样本。
    // 三档依次放宽横盘区间、提高单股预算、放宽余仓的跟踪止损。
    let v = x.variant;
    let now = x.t + 1;
    let spread = x.ask - x.bid;
    let book = x.bid > 0 && spread > 0 && spread <= 6;
    let mid = if book { (x.ask + x.bid) / 2 } else { x.mark };
    let lead = mid - x.mark;
    if x.pos == 0 {
        if s[9] > 0 {
            s[11] = now + 21;
        }
        s[8] = 1;
        s[9] = 0;
        s[10] = mid;
    }
    // 每隔至少23个个人tick存一次有效报价，分别查找接近90和40个tick前的观察。
    let old = if s[0] > 0 && now - s[0] >= 68 {
        s[1]
    } else if s[2] > 0 && now - s[2] >= 68 {
        s[3]
    } else if s[4] > 0 && now - s[4] >= 68 {
        s[5]
    } else {
        s[7]
    };
    let stamp = if s[0] > 0 && now - s[0] >= 68 {
        s[0]
    } else if s[2] > 0 && now - s[2] >= 68 {
        s[2]
    } else if s[4] > 0 && now - s[4] >= 68 {
        s[4]
    } else {
        s[6]
    };
    let recent = if s[0] > 0 && now - s[0] >= 30 {
        s[1]
    } else if s[2] > 0 && now - s[2] >= 30 {
        s[3]
    } else {
        s[5]
    };
    let seen = if s[0] > 0 && now - s[0] >= 30 {
        s[0]
    } else if s[2] > 0 && now - s[2] >= 30 {
        s[2]
    } else {
        s[4]
    };
    let long = stamp > 0 && now - stamp <= 120;
    let short = seen > 0 && now - seen <= 58;
    let flat90 = long && mid - old >= -1 - v && mid - old <= 6 + v;
    let flat40 = short && mid - recent >= -v && mid - recent <= 7 + v;
    let late = (long && mid - old >= 11) || (short && mid - recent >= 11);
    if book && (s[0] == 0 || now - s[0] >= 23) {
        s[6] = s[4];
        s[7] = s[5];
        s[4] = s[2];
        s[5] = s[3];
        s[2] = s[0];
        s[3] = s[1];
        s[0] = now;
        s[1] = mid;
    }
    if x.pos == 0 {
        if !book || spread > 4 || now < s[11] || lead < 4 || late {
            return (0, 0, 0);
        }
        if !flat90 && !flat40 {
            return (0, 0, 0);
        }
        let weight = if flat90 { 36 + 10 * v } else { 28 + 9 * v };
        let cap = x.ask + 2;
        let qty = (x.equity / 100 * weight).min(x.cash).max(0) / (cap + x.fee + 1);
        return (qty, cap, 0);
    }
    s[9] = s[9].max(x.pos);
    if book {
        s[10] = s[10].max(mid);
    }
    let stop = mid <= x.basis - 10 - v * 2 || mid <= s[10] - 12 - 2 * v;
    let stale = (x.held >= 65 && lead <= 0) || (x.held >= 98 && lead < 4);
    if lead <= -4 || stop || stale {
        s[8] = 0;
    }
    // 开局库存和转弱后剩余的仓位都直接退出。
    if s[8] == 0 {
        if x.bid > 0 {
            return (-x.pos, (x.bid - 5).max(1), 0);
        }
        return (-x.pos, x.mark.max(1), 3);
    }
    let first = x.pos > 2 * s[9] / 3;
    let keep = if first { 2 * s[9] / 3 } else { s[9] / 3 };
    if x.pos <= keep {
        return (0, 0, 0);
    }
    let offer = x.basis + 2 * x.fee + if first { 16 } else { 32 };
    if x.live < 0 && x.px == offer {
        return (0, 0, -1);
    }
    return (keep - x.pos, offer, 45);
}
