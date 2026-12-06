use bot_api::{Price, Qty, Side};

// Sorted pages of price levels. A threshold query adds whole pages and scans
// just the page straddling the threshold. Matching still uses the FIFO book.
#[derive(Default)]
pub(super) struct RangeDepth {
    pages: Vec<Page>,
}

#[derive(Default)]
struct Page {
    levels: Vec<(Price, Qty, usize)>,
    qty: Qty,
    orders: usize,
}

impl Page {
    fn from_levels(levels: Vec<(Price, Qty, usize)>) -> Self {
        Self {
            qty: levels.iter().map(|l| l.1).sum(),
            orders: levels.iter().map(|l| l.2).sum(),
            levels,
        }
    }
}

impl RangeDepth {
    const MAX: usize = 48;

    pub fn set(&mut self, price: Price, qty: Qty, orders: usize) {
        if self.pages.is_empty() {
            self.pages.push(Page::default());
        }
        let i = self.pages[1..].partition_point(|p| p.levels[0].0 <= price);
        let page = &mut self.pages[i];
        let pos = page.levels.partition_point(|l| l.0 < price);
        if pos < page.levels.len() && page.levels[pos].0 == price {
            let old = &mut page.levels[pos];
            page.qty -= old.1;
            page.orders -= old.2;
            if orders == 0 {
                page.levels.remove(pos);
            } else {
                *old = (price, qty, orders);
            }
        } else {
            page.levels.insert(pos, (price, qty, orders));
        }
        page.qty += qty;
        page.orders += orders;
        if page.levels.len() > Self::MAX {
            let next = Page::from_levels(page.levels.split_off(Self::MAX / 2));
            page.qty -= next.qty;
            page.orders -= next.orders;
            self.pages.insert(i + 1, next);
        } else if page.levels.is_empty() {
            self.pages.remove(i);
        } else if page.levels.len() < Self::MAX / 4 && self.pages.len() > 1 {
            let left = i.saturating_sub(1);
            if self.pages[left].levels.len() + self.pages[left + 1].levels.len() <= Self::MAX {
                let right = self.pages.remove(left + 1);
                let page = &mut self.pages[left];
                page.levels.extend(right.levels);
                page.qty += right.qty;
                page.orders += right.orders;
            }
        }
    }

    // Return total and marketable (quantity, order count), including the boundary.
    pub fn query(&self, side: Side, threshold: Price) -> [(Qty, usize); 2] {
        let mut total = (0, 0);
        let mut lower = (0, 0);
        let below = |p| p < threshold || (side == Side::Sell && p == threshold);
        for page in &self.pages {
            total.0 += page.qty;
            total.1 += page.orders;
            if below(page.levels.last().unwrap().0) {
                lower.0 += page.qty;
                lower.1 += page.orders;
            } else if below(page.levels[0].0) {
                for &(_, qty, orders) in page.levels.iter().take_while(|l| below(l.0)) {
                    lower.0 += qty;
                    lower.1 += orders;
                }
            }
        }
        let near = if side == Side::Buy {
            (total.0 - lower.0, total.1 - lower.1)
        } else {
            lower
        };
        [total, near]
    }
}
