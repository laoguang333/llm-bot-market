//! Product-specific panel, evaluated once at each scale's bar close.
//! A panel packs 6 objectives x 5 input masks x 4 training-day partitions.
use super::*;
use std::fs;

pub(super) const COUNT: usize = 120;
const H: usize = 12;
const WIDTH: usize = COUNT * H;
pub(super) type Opinions = [[f32; 2]; COUNT];

#[derive(Default, Deserialize, Serialize, Clone, Copy, PartialEq, Debug)]
#[serde(rename_all = "lowercase")]
pub(super) enum Allocation {
    #[default]
    Legacy,
    Consensus,
    Diverse,
    Amplified,
}

// Every consecutive block of 600 accounts covers all five scales and
// 120 opinions. Avoid associating one objective with high-frequency owners.
pub(super) fn member(owner: usize) -> usize {
    let i = owner - 1;
    (37 * (i / 5) + 29 * (i % 5)) % COUNT
}

#[derive(Deserialize)]
pub(super) struct Panel {
    code: String,
    unit: f32,
    mean: Vec<f32>,
    std: Vec<f32>,
    input: Vec<f32>,
    check: Vec<[f32; 2]>,
    #[serde(skip)]
    data: Vec<f32>,
}

impl Panel {
    pub(super) fn load(root: &Path, code: &str, unit: f32) -> Result<Self> {
        let mut p: Self = serde_json::from_slice(&fs::read(root.join(format!("{code}.json")))?)?;
        let raw = fs::read(root.join(format!("{code}.bin")))?;
        ensure!(
            p.code == code
                && p.unit == unit
                && p.mean.len() == 48
                && p.std.len() == 48
                && p.std.iter().all(|&v| v > 0.)
                && p.input.len() == 48
                && p.check.len() == COUNT
                && raw.len() == 4 * (51 * WIDTH + 2 * COUNT),
            "bad ensemble metadata"
        );
        p.data = raw
            .as_chunks::<4>()
            .0
            .iter()
            .copied()
            .map(f32::from_le_bytes)
            .collect();
        ensure!(p.data.iter().all(|v| v.is_finite()), "bad ensemble weights");
        let out = p.predict(p.input.as_slice().try_into().unwrap());
        ensure!(
            out.iter()
                .flatten()
                .zip(p.check.iter().flatten())
                .all(|(a, b)| (a - b).abs() < 1e-4),
            "panel parity"
        );
        Ok(p)
    }
    pub(super) fn predict(&self, x: [f32; 48]) -> Opinions {
        let mut reflected = x;
        reflect(&mut reflected);
        let (matrix, tail) = self.data.split_at(48 * WIDTH);
        let mut a: [f32; WIDTH] = tail[..WIDTH].try_into().unwrap();
        let mut b = a;
        // Adjacent lanes are independent. Reuse the weight row for both views.
        for (j, w) in matrix.as_chunks::<WIDTH>().0.iter().enumerate() {
            let normalize = |v: f32| ((v - self.mean[j]) / self.std[j]).clamp(-5., 5.);
            let u = normalize(x[j]);
            let v = normalize(reflected[j]);
            for k in 0..WIDTH {
                a[k] += u * w[k];
                b[k] += v * w[k];
            }
        }
        std::array::from_fn(|i| {
            let mut dir = 0.;
            let mut vol = tail[3 * WIDTH + i];
            for k in i * H..(i + 1) * H {
                let f = a[k].tanh();
                let m = b[k].tanh();
                dir += (f - m) * tail[WIDTH + k];
                vol += 0.5 * (f + m) * tail[2 * WIDTH + k];
            }
            [0.5 * dir * tail[3 * WIDTH + COUNT + i], vol]
        })
    }
}

pub(super) fn reflect(x: &mut [f32; 48]) {
    for r in x.as_chunks_mut::<16>().0 {
        r.swap(1, 2);
        r.swap(14, 15);
        for j in [0, 3, 4, 6, 8, 10, 11, 12, 13, 14, 15] {
            r[j] = -r[j];
        }
    }
}

pub(super) fn benchmark(root: &Path, code: &str, unit: f32, input: &Path) -> Result<()> {
    use std::{hint::black_box, time::Instant};
    let panel = Panel::load(root, code, unit)?;
    let raw = fs::read(input)?;
    ensure!(raw.len() == 512 * 48 * 4, "expected 512 panel inputs");
    let x: Vec<[f32; 48]> = raw
        .as_chunks::<192>()
        .0
        .iter()
        .map(|row| {
            std::array::from_fn(|i| f32::from_le_bytes(row[i * 4..i * 4 + 4].try_into().unwrap()))
        })
        .collect();
    let output: Vec<_> = x.iter().flat_map(|&v| panel.predict(v)).collect();
    let mut timings = vec![];
    for _ in 0..3 {
        let start = Instant::now();
        for _ in 0..8 {
            for &v in &x {
                black_box(panel.predict(black_box(v)));
            }
        }
        timings.push(start.elapsed().as_secs_f64() * 1e6 / (8 * x.len()) as f64);
    }
    println!("{}", serde_json::json!({"pred":output,"cpu_us":timings}));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn complete_assignment_and_parity() {
        let mut seen = [[false; COUNT]; 5];
        for i in 1..=600 {
            seen[(i - 1) % 5][member(i)] = true;
        }
        assert!(seen.iter().flatten().all(|v| *v));
        let dir = Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../models/retail-v6"
        ));
        for (code, unit) in [("v", 4.), ("l", 4.), ("pp", 4.), ("p", 8.), ("bu", 3.)] {
            let panel = Panel::load(dir, code, unit).unwrap();
            let mut x = panel.input.as_slice().try_into().unwrap();
            let original = panel.predict(x);
            reflect(&mut x);
            let inverted = panel.predict(x);
            for (a, b) in original.iter().zip(inverted) {
                assert_eq!(a[0], -b[0]);
                assert_eq!(a[1], b[1]);
            }
        }
    }
    #[test]
    fn masks_hold_in_deployed_network() {
        let dir = Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../models/retail-v6"
        ));
        let p = Panel::load(dir, "v", 4.).unwrap();
        let x: [f32; 48] = p.input.as_slice().try_into().unwrap();
        let original = p.predict(x);
        for j in 5..13 {
            let mut changed = x;
            changed[j] += 5.;
            let f = p.predict(changed);
            for i in 0..COUNT {
                let view = i / 4 % 5;
                let visible = match j {
                    5 => view > 0,
                    6..=9 => matches!(view, 2 | 4),
                    _ => matches!(view, 3 | 4),
                };
                if !visible {
                    assert_eq!(original[i], f[i]);
                }
            }
        }
    }
}
