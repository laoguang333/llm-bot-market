//! Packed training rows with exact links. Only root_ids enter the original
//! coarse index. A candidate's index is its chronological row at this clock.
use super::*;

fn word(row: &[u8], i: usize) -> i32 {
    i32::from_le_bytes(row[4 * i..4 * i + 4].try_into().unwrap())
}

impl Head {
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
        let bytes = fs::read(&path)?;
        ensure!(
            bytes.len() == width * self.count,
            "wrong size for {}",
            path.display()
        );
        self.cases.reserve_exact(self.count);
        self.keys.reserve_exact(self.count);
        self.next.reserve_exact(self.count);
        if i > 0 {
            self.children.reserve_exact(self.count);
        }
        for (row, b) in bytes.chunks_exact(width).enumerate() {
            let int = |k| i64::from(word(b, k));
            let successor = word(b, 9);
            let child = word(b, 10);
            ensure!(
                (-1..self.count as i32).contains(&successor) && (0..10_000).contains(&word(b, 1)),
                "bad row link or contract"
            );
            if i == 0 {
                ensure!(child == -1, "leaf has a child");
            } else {
                self.children.push([usize::try_from(child)?; 6]);
            }
            self.next.push(usize::try_from(successor).ok());
            self.keys.push(std::array::from_fn(|j| word(b, 11 + j)));
            self.cases.push(Case {
                row,
                day: word(b, 0),
                contract: format!("{code}{:04}", word(b, 1)),
                ms: word(b, 2),
                ohlcv: std::array::from_fn(|j| int(3 + j)),
                plan: Example {
                    atr20: int(8),
                    raw: std::array::from_fn(|j| int(35 + j)),
                    layers: std::array::from_fn(|j| int(59 + j)),
                    profile: (0..slices)
                        .map(|k| [int(83 + 2 * k), int(84 + 2 * k)])
                        .collect(),
                    residual: [0.; 4],
                },
            });
        }
        Ok(())
    }

    fn connect_to(&mut self, child: &Head) -> Result<()> {
        let n = self.seconds / child.seconds;
        for (a, links) in self.cases.iter().zip(&mut self.children) {
            let mut sum = [a.ohlcv[0]; 5];
            sum[4] = 0;
            for j in 0..n {
                if j != 0 {
                    links[j] = child.next[links[j - 1]]
                        .ok_or_else(|| anyhow::anyhow!("incomplete subperiod"))?;
                }
                let b = child
                    .cases
                    .get(links[j])
                    .ok_or_else(|| anyhow::anyhow!("child out of range"))?;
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
