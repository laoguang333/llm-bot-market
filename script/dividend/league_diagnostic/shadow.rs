// Offline diagnostic. Live matching, not this approximation, determines admission.
fn replay(data: &[i64], qty: i64, variant: i64, id: i64, exposure: &mut [f64]) -> [f64; 5] {
    let mut s = [[0i64; 16]; 5];
    let mut pos = [qty; 5];
    let mut cost = [1200 * qty; 5];
    let mut since = [0; 5];
    let mut live = [(0i64, 0i64, 0i64); 5];
    let initial = qty * 12000;
    let mut cash = initial / 2;
    let mut mark = [1200; 5];
    let mut traded = 0;
    let mut peak = initial;
    let mut dd = 0.0f64;
    let mut days = [0.; 30];
    let mut j = 0;
    let mut history = History::default();
    for a in data.chunks_exact(75) {
        let t = a[0];
        if t % 1200 >= 1080 {
            continue;
        }
        let take = (t + id * 17 + id * id * 3) % (112 + id * 4) < (42 + id * 2);
        let lags = if take {
            history.observe(
                t,
                std::array::from_fn(|i| {
                    let b = &a[i * 15..][..15];
                    public_price(b[4], b[5], b[2])
                }),
            )
        } else {
            [[Lag::default(); 4]; 5]
        };
        for i in 0..5 {
            let b = &a[i * 15..][..15];
            mark[i] = b[2];
            let (bid, ask) = (b[4], b[5]);
            let (order, price, start) = live[i];
            let mut fill = 0;
            let mut px = price;
            let mut good = 1;
            if order > 0 && ((ask > 0 && ask <= price) || (b[10] > 0 && b[10] < price)) {
                fill = order.min(b[7].max(b[14]).max(1));
            } else if order < 0 && (bid >= price || b[11] > price) {
                fill = -(-order).min(b[6].max(b[13]).max(1));
            } else if take {
                let mut reserved = 0;
                for z in live {
                    reserved += z.0.max(0) * (z.1 + 1)
                }
                let x = View {
                    h30: lags[i][0],
                    h90: lags[i][1],
                    h300: lags[i][2],
                    h900: lags[i][3],
                    t,
                    stock: i as i64,
                    id,
                    variant,
                    mark: b[2],
                    last: b[3],
                    bid,
                    ask,
                    bq: b[6],
                    aq: b[7],
                    b2: b[8],
                    a2: b[9],
                    low: b[10],
                    high: b[11],
                    vwap: b[12],
                    buy: b[13],
                    sell: b[14],
                    pos: pos[i],
                    basis: (cost[i] + pos[i] - 1) / pos[i].max(1),
                    held: if pos[i] == 0 { 0 } else { t - since[i] },
                    cash: (cash - reserved).max(0),
                    initial,
                    equity: cash + (0..5).map(|k| pos[k] * mark[k]).sum::<i64>(),
                    live: order,
                    px: price,
                    age: if order == 0 { 0 } else { t - start },
                    fee: 1,
                };
                let (q, p, ttl) = decide(&x, &mut s[i]);
                if order != 0 {
                    if ttl >= 0 && (q.signum() != order.signum() || price != p || x.age >= ttl) {
                        live[i] = (0, 0, 0)
                    }
                    continue;
                }
                if p <= 0 || q == 0 || ttl < 0 {
                    continue;
                }
                good = ttl;
                live[i] = (q.clamp(-pos[i], x.cash / (p + 1)), p, t);
                if q > 0 && ask > 0 && p >= ask {
                    fill = live[i].0.min(b[7]);
                    px = ask;
                }
                if q < 0 && bid >= p {
                    fill = live[i].0.max(-b[6]);
                    px = bid;
                }
            }
            if good == 0 {
                live[i] = (0, 0, 0)
            } else {
                live[i].0 -= fill;
                if live[i].0 == 0 {
                    live[i] = (0, 0, 0)
                }
            }
            if fill > 0 {
                if pos[i] == 0 {
                    since[i] = t
                }
                cost[i] += fill * (px + 1);
            }
            if fill < 0 {
                cost[i] = cost[i] * (pos[i] + fill) / pos[i];
            }
            cash -= px * fill + fill.abs();
            traded += fill.abs();
            pos[i] += fill;
        }
        let nav = cash + (0..5).map(|k| pos[k] * mark[k]).sum::<i64>();
        if t % 30 == 29 && t >= 240 {
            for k in 0..5 {
                exposure[(t / 30) as usize * 5 + k] +=
                    (pos[k] * mark[k]) as f64 / (initial as f64 * 8.);
            }
        }
        peak = peak.max(nav);
        dd = dd.max(1. - nav as f64 / peak as f64);
        j = (t / 1200) as usize;
        days[j] = nav as f64 / initial as f64 - 1.;
    }
    [
        days[0] * 100.,
        days[3] * 100.,
        days[j] * 100.,
        dd * 100.,
        traded as f64,
    ]
}
fn main() {
    let qty = std::env::args().nth(1).unwrap().parse().unwrap();
    let prefix = std::env::args()
        .nth(2)
        .unwrap_or("runs/evo/probe".to_owned());
    let mut exposures = vec![vec![0.; 6000 * 3]; 3];
    for seed in 811..814 {
        let file = std::fs::read(format!("{prefix}/{seed}.bin")).unwrap();
        assert_eq!(file.len(), 600 * 32400, "incomplete public tape");
        let data: Vec<_> = file
            .chunks_exact(8)
            .map(|x| i64::from_le_bytes(x.try_into().unwrap()))
            .collect();
        print!("{seed} days {:.1}", data.len() as f64 / 81000.);
        for v in 0..3 {
            let mut sums = [0.; 5];
            let start = (seed - 811) * 6000;
            for id in 0..8 {
                let r = replay(
                    &data,
                    qty,
                    v,
                    id,
                    &mut exposures[v as usize][start..start + 6000],
                );
                for k in 0..5 {
                    sums[k] += r[k] / 8.;
                }
            }
            print!(
                " {v} [{:.2} {:.2} {:.2} dd{:.2} vol{:.0}]",
                sums[0], sums[1], sums[2], sums[3], sums[4]
            );
        }
        println!();
    }
    if let Some(dst) = std::env::args().nth(3) {
        let bytes: Vec<u8> = exposures
            .iter()
            .flatten()
            .flat_map(|x| x.to_le_bytes())
            .collect();
        std::fs::write(dst, bytes).unwrap();
    }
}
