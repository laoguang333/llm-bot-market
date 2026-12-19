//! Extra ledger and examples exist only for an explicitly audited game.
//! Policies cannot consult this book. Nothing here is serialized mid-game.
use super::*;

#[derive(Clone)]
struct Balance {
    pos: i64,
    ledger: i64,
    lots: i64,
}

#[derive(Clone)]
pub(super) struct Check {
    seats: Vec<Option<Balance>>,
    // One example per motive and direction. Prefer a direct interaction
    // with the test account when one occurs. Never select on profitability.
    receipts: [[Option<Value>; 2]; 6],
}

impl Check {
    pub(super) fn new(w: &World, seats: &[Option<Seat>]) -> Self {
        Self {
            seats: seats
                .iter()
                .enumerate()
                .map(|(id, s)| {
                    s.as_ref().map(|_| Balance {
                        pos: w.a[id].pos,
                        ledger: w.a[id].ledger,
                        lots: 0,
                    })
                })
                .collect(),
            receipts: Default::default(),
        }
    }

    pub(super) fn clear_examples(&mut self) {
        self.receipts = Default::default();
    }

    pub(super) fn replay(&mut self, prints: &[TapeEntry]) {
        for e in prints {
            let qty = if e.aggressor == Buy { e.qty } else { -e.qty };
            for (id, n) in [(e.taker, qty), (e.maker, -qty)] {
                if let Some(Some(a)) = self.seats.get_mut(id as usize) {
                    a.pos += n;
                    a.ledger += n * e.price;
                    a.lots += e.qty;
                }
            }
        }
    }

    pub(super) fn verify(&self, id: usize, a: &Account, seat: &Seat) -> Result<()> {
        let b = self.seats[id].as_ref().unwrap();
        ensure!(
            (b.pos, b.ledger, b.lots) == (a.pos, a.ledger, seat.traded),
            "behavioral account {id} disagrees with tape"
        );
        Ok(())
    }

    pub(super) fn record(
        &mut self,
        order: &Request,
        input: Snapshot,
        now: &Account,
        prints: &[TapeEntry],
    ) {
        let a = input.own;
        let sign = order.signed.signum();
        match order.why {
            Motive::Chase => {
                assert_eq!(a.position, 0);
                assert_eq!(sign, input.signal.swing.signum());
            }
            Motive::Stop => assert!(a.gain < 0. && a.position.abs() <= a.cap),
            Motive::Bank => assert!(a.gain > 0.),
            Motive::Margin => assert!(a.position.abs() > a.cap),
            Motive::Rotate => assert_ne!(a.position, 0),
            Motive::BidOffer => assert_eq!(a.position, 0),
            Motive::Passive => unreachable!(),
        }
        if a.position == 0 {
            assert!(order.signed.abs() <= a.cap);
        } else {
            assert!(sign * a.position < 0 && order.signed.abs() <= a.position.abs());
        }
        let filled = prints.iter().map(|e| e.qty).sum::<i64>();
        let value = prints.iter().map(|e| e.qty * e.price).sum::<i64>();
        assert_eq!(now.pos - a.position, sign * filled);
        assert_eq!(now.ledger - input.ledger, sign * value);
        assert!(filled <= order.signed.abs());
        if filled == 0 {
            return;
        }
        let slot = &mut self.receipts[order.why as usize][usize::from(sign < 0)];
        let direct = prints
            .iter()
            .filter(|e| e.maker == 0)
            .map(|e| e.qty)
            .sum::<i64>();
        if slot
            .as_ref()
            .is_some_and(|v| direct == 0 || v["player_lots"] != 0)
        {
            return;
        }
        let x = input.signal;
        *slot = Some(json!({
            "reason":NAMES[order.why as usize],"account":input.id,"at":input.at,
            "before":a.position, "cost":(a.position!=0).then_some(input.avg),
            "mark":input.mark,"cap":a.cap,"gain":a.gain,"lag":input.lag,
            "signal_price":x.last,"swing":x.swing,"fast":x.fast,
            "activity":x.activity,"imbalance":x.imbalance,
            "order":order.signed,"filled":sign*filled,"price":value as f64/filled as f64,
            "after":now.pos,"player_lots":direct
        }));
    }

    pub(super) fn examples(&self) -> Vec<&Value> {
        self.receipts.iter().flatten().flatten().collect()
    }
}

pub(super) struct Snapshot {
    pub id: usize,
    pub at: usize,
    pub own: Wallet,
    pub signal: Signal,
    pub lag: usize,
    pub mark: i64,
    pub avg: f32,
    pub ledger: i64,
}
