//! v3 keeps immutable rows in their on-disk representation. The hot index
//! contains distinct-date search roots, not the labels of every child.
//! Decode one schedule at a time into a reusable buffer. v1/v2 still read JSON.
use super::*;

struct PackedRow<'a>(&'a [u8]);

impl PackedRow<'_> {
    fn word(&self, i: usize) -> i32 {
        i32::from_le_bytes(self.0[4 * i..4 * i + 4].try_into().unwrap())
    }

    fn int(&self, i: usize) -> i64 {
        i64::from(self.word(i))
    }

    fn key(&self) -> Key {
        // An out-of-range word must still fail validation (e.g. 65536
        // cannot truncate to a valid zero key).
        std::array::from_fn(|j| i16::try_from(self.word(11 + j)).unwrap_or(i16::MAX))
    }

    fn plan(&self, buf: &mut Example) {
        buf.atr20 = self.int(8);
        buf.raw = std::array::from_fn(|j| self.int(35 + j));
        buf.layers = std::array::from_fn(|j| self.int(59 + j));
        buf.profile.clear();
        buf.profile
            .extend(self.0[83 * 4..].as_chunks::<8>().0.iter().map(|pair| {
                let v = PackedRow(pair);
                [v.int(0), v.int(1)]
            }));
        buf.residual = [0.; 4];
    }
}

pub(super) struct Rows {
    data: Vec<u8>,
    width: usize,
}

impl Rows {
    fn get(&self, i: usize) -> PackedRow<'_> {
        PackedRow(&self.data[i * self.width..(i + 1) * self.width])
    }
}

#[derive(PartialEq)]
enum Contract<'a> {
    Legacy(&'a str),
    Month(i32),
}

pub(super) struct Source<'a> {
    pub(super) row: usize,
    pub(super) day: i32,
    contract: Contract<'a>,
    pub(super) ms: i32,
    pub(super) ohlcv: [i64; 5],
}

impl Source<'_> {
    pub(super) fn symbol(&self, code: &str) -> String {
        match self.contract {
            Contract::Month(month) => format!("{code}{month:04}"),
            Contract::Legacy(text) => text.to_owned(),
        }
    }

    pub(super) fn follows(&self, prev: &Self, delta: i32) -> bool {
        self.day == prev.day
            && self.contract == prev.contract
            && self.ohlcv[0] == prev.ohlcv[3]
            && self.ms == (prev.ms + delta) % 86_400_000
    }
}

impl Head {
    pub(super) fn len(&self) -> usize {
        if self.packed.is_some() {
            self.count
        } else {
            self.cases.len()
        }
    }

    pub(super) fn source(&self, i: usize) -> Source<'_> {
        if let Some(rows) = &self.packed {
            let row = rows.get(i);
            Source {
                row: i,
                day: row.word(0),
                contract: Contract::Month(row.word(1)),
                ms: row.word(2),
                ohlcv: std::array::from_fn(|j| row.int(3 + j)),
            }
        } else {
            let case = &self.cases[i];
            Source {
                row: case.row,
                day: case.day,
                contract: Contract::Legacy(&case.contract),
                ms: case.ms,
                ohlcv: case.ohlcv,
            }
        }
    }

    // The native successor is already present on every packed row.
    // Retain the separate vector only for the older JSON encoding.
    pub(super) fn successor(&self, i: usize) -> Option<usize> {
        match &self.packed {
            Some(rows) => usize::try_from(rows.get(i).word(9)).ok(),
            None => self.next[i],
        }
    }

    pub(super) fn child(&self, row: usize, offset: usize) -> usize {
        self.children[row][offset] as usize
    }

    pub(super) fn stored_key(&self, i: usize) -> Key {
        match &self.packed {
            Some(rows) => rows.get(i).key(),
            None => self.keys[i],
        }
    }

    pub(super) fn plan<'a>(&'a self, i: usize, buf: &'a mut Example) -> &'a Example {
        if let Some(rows) = &self.packed {
            rows.get(i).plan(buf);
            buf
        } else {
            &self.cases[i].plan
        }
    }

    pub(super) fn budget(&self, i: usize) -> (i64, [i64; 4]) {
        if let Some(rows) = &self.packed {
            let row = rows.get(i);
            (
                row.int(8),
                std::array::from_fn(|s| (0..4).map(|q| row.int(35 + 4 * q + s)).sum()),
            )
        } else {
            let p = &self.cases[i].plan;
            (
                p.atr20,
                std::array::from_fn(|s| (0..4).map(|q| p.raw[4 * q + s]).sum()),
            )
        }
    }

    pub(super) fn read_rows(&mut self, dir: &Path, code: &str, i: usize) -> Result<()> {
        let slices = [4, 12, 60, 180][i];
        let width = 4 * (83 + 2 * slices);
        ensure!(
            (K..=2_000_000).contains(&self.count)
                && self.cases.is_empty()
                && self.keys.is_empty()
                && self.next.is_empty(),
            "invalid packed history"
        );
        let path = dir.join(format!("{code}-{}.rows", self.seconds));
        let data = fs::read(&path)?;
        ensure!(
            data.len() == width * self.count,
            "wrong size for {}",
            path.display()
        );
        if i > 0 {
            self.children.reserve_exact(self.count);
        }
        for b in data.chunks_exact(width) {
            let row = PackedRow(b);
            let successor = row.word(9);
            let child = row.word(10);
            ensure!(
                (-1..self.count as i32).contains(&successor) && (0..10_000).contains(&row.word(1)),
                "bad row link or contract"
            );
            if i == 0 {
                ensure!(child == -1, "leaf has a child");
            } else {
                self.children.push([u32::try_from(child)?; 6]);
            }
        }
        self.packed = Some(Rows { data, width });
        Ok(())
    }

    // Check even rows outside the coarse index. A parent can select any
    // linked child. Use the same schedule invariants for every book version.
    pub(super) fn validate_sources(&self, length: usize, code: &str) -> Result<()> {
        let mut buf = Example::default();
        for i in 0..self.len() {
            let e = self.source(i);
            let plan = self.plan(i, &mut buf);
            let [o, h, l, c, v] = e.ohlcv;
            let raw = &plan.raw;
            if let Contract::Legacy(contract) = e.contract {
                ensure!(
                    contract
                        .strip_prefix(code)
                        .is_some_and(|m| m.len() == 4 && m.bytes().all(|b| b.is_ascii_digit()))
                        && (i == 0 || i == self.roots || self.cases[i - 1].row < e.row),
                    "invalid legacy symbol or row"
                );
            }
            ensure!(
                (20260101..20261001).contains(&e.day)
                    && (0..86400000).contains(&e.ms)
                    && [o, h, l, c].iter().all(|p| (1..10_000_000).contains(p))
                    && l <= o.min(c)
                    && h >= o.max(c)
                    && plan.valid(length)
                    && h - o + 1 == raw[16]
                    && o - l + 1 == raw[17]
                    && (0..4).map(|k| raw[k * 4] + raw[k * 4 + 1]).sum::<i64>() == v
                    && self.stored_key(i).iter().all(|x| (-CAP..=CAP).contains(x)),
                "invalid source case {i} on {length} clock"
            );
        }
        Ok(())
    }

    fn connect_to(&mut self, child: &Head) -> Result<()> {
        let n = self.seconds / child.seconds;
        for i in 0..self.len() {
            let a = self.source(i);
            let mut links = self.children[i];
            let mut sum = [a.ohlcv[0]; 5];
            sum[4] = 0;
            for j in 0..n {
                if j != 0 {
                    let next = child
                        .successor(links[j - 1] as usize)
                        .ok_or_else(|| anyhow::anyhow!("incomplete subperiod"))?;
                    links[j] = u32::try_from(next)?;
                }
                let k = links[j] as usize;
                ensure!(k < child.len(), "child out of range");
                let b = child.source(k);
                let [o, h, l, c, v] = b.ohlcv;
                ensure!(
                    a.day == b.day
                        && a.contract == b.contract
                        && sum[3] == o
                        && (a.ms + (j * child.seconds * 1000) as i32) % 86_400_000 == b.ms,
                    "noncontiguous subperiod"
                );
                sum[1] = sum[1].max(h);
                sum[2] = sum[2].min(l);
                sum[3] = c;
                sum[4] += v;
            }
            ensure!(sum == a.ohlcv, "inconsistent parent and child bars");
            self.children[i] = links;
        }
        Ok(())
    }
}

impl Cases {
    pub(super) fn connect(&mut self) -> Result<()> {
        for i in 1..4 {
            let (lower, upper) = self.heads.split_at_mut(i);
            upper[0].connect_to(&lower[i - 1])?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> Head {
        let check = json!({"x":[],"indices":vec![0; 8], "distance":vec![0; 8]});
        let mut head: Head = serde_json::from_value(json!({
            "seconds":10, "center": vec![0.; D], "multiplier":vec![1.; D],
            "centers":[], "labels":[], "checks":vec![check; 4],
        }))
        .unwrap();
        let mut words = [0i32; 91];
        words[..11].copy_from_slice(&[20260303, 520, 32100000, 100, 103, 98, 101, 20, 52, -1, -1]);
        words[11] = -384;
        words[34] = 384;
        words[51..59].copy_from_slice(&[4, 3, 0, -1, 6, 8, 4, 5]);
        for q in 0..4 {
            words[35 + 4 * q..39 + 4 * q].copy_from_slice(&[2, 3, 1, 2]);
            words[59 + 6 * q..61 + 6 * q].copy_from_slice(&[1, 2]);
            words[83 + 2 * q..85 + 2 * q].copy_from_slice(&[2, 3]);
        }
        let bytes: Vec<u8> = words.into_iter().flat_map(i32::to_le_bytes).collect();
        head.packed = Some(Rows {
            width: bytes.len(),
            data: bytes,
        });
        head.count = 1;
        head
    }

    #[test]
    fn packed_and_json_have_identical_budgets_and_labels() -> Result<()> {
        let mut h = fixture();
        let label = h.source(0);
        assert_eq!(label.day, 20260303);
        assert_eq!(label.ms, 32100000);
        assert_eq!(label.symbol("pp"), "pp0520");
        let key = h.stored_key(0);
        assert_eq!((key[0], key[D - 1]), (-CAP, CAP));
        h.validate_sources(20, "pp")?;
        let mut buf = Example::default();
        buf.profile.push([30, 50]);
        let example = h.plan(0, &mut buf);
        assert_eq!(example.profile, vec![[2, 3]; 4]);
        assert_eq!(&example.raw[16..], [4, 3, 0, -1, 6, 8, 4, 5]);
        assert_eq!(&example.layers[..6], [1, 2, 0, 0, 0, 0]);
        let budget = h.budget(0);
        assert_eq!(budget, (52, [8, 12, 4, 8]));
        let case = Case {
            day: label.day,
            ms: label.ms,
            contract: label.symbol("pp"),
            row: 0,
            ohlcv: label.ohlcv,
            plan: buf,
        };
        h.cases.push(case);
        h.keys.push(key);
        h.packed = None;
        h.validate_sources(20, "pp")?;
        assert_eq!(h.budget(0), budget);
        assert_eq!(h.source(0).symbol("pp"), "pp0520");
        Ok(())
    }

    #[test]
    fn native_successor_is_read_from_the_correct_storage() {
        let mut h = fixture();
        assert_eq!(h.successor(0), None);
        let next = &mut h.packed.as_mut().unwrap().data[36..40];
        next.copy_from_slice(&i32::to_le_bytes(100_001));
        assert_eq!(h.successor(0), Some(100_001));
        h.packed = None;
        h.next = vec![Some(31), None];
        assert_eq!(h.successor(0), Some(31));
        assert_eq!(h.successor(1), None);
    }

    #[test]
    fn corrupt_unindexed_rows_are_rejected_before_any_decisions() {
        for (slot, value) in [
            (0, 20261001),
            (2, -1),
            (7, 19),
            (8, 0),
            (11, 385),
            (11, 65536),
            (35, -1),
            (59, 7),
            (90, 0),
        ] {
            let mut head = fixture();
            let data = &mut head.packed.as_mut().unwrap().data;
            data[4 * slot..4 * slot + 4].copy_from_slice(&i32::to_le_bytes(value));
            assert!(head.validate_sources(20, "p").is_err(), "slot {slot}");
        }
    }
}
