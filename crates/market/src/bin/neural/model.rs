//! PyTorch GRU in r,z,n order. One common public encoder and 32 trained readouts.
use anyhow::{ensure, Result};
use serde::Deserialize;
use std::{fs, path::Path};

const H: usize = 24;
const N: usize = 225;
pub type Action = [i64; 5];

#[derive(Deserialize)]
pub struct Model {
    pub code: String,
    mean: [f32; 7],
    sd: [f32; 7],
    templates: Vec<Vec<Action>>,
    pub init_depth: i64,
    pub scale: i64,
    golden_input: Vec<[f32; 7]>,
    golden: Vec<f32>,
    #[serde(skip)]
    params: Vec<f32>,
    #[serde(skip)]
    private: Vec<f32>,
}

#[derive(Default)]
pub struct State([f32; H]);

fn dot<const D: usize>(w: &[f32], x: &[f32; D]) -> f32 {
    let mut lanes = [0.0; 4];
    for i in 0..D {
        lanes[i % 4] += w[i] * x[i];
    }
    lanes.into_iter().sum()
}

impl Model {
    pub fn load(root: &Path, code: &str) -> Result<Self> {
        let mut m: Model =
            serde_json::from_slice(&fs::read(root.join(format!("{code}.model.json")))?)?;
        let raw = fs::read(root.join(format!("{code}.bin")))?;
        let private = fs::read(root.join(format!("{code}.private.bin")))?;
        ensure!(
            private.len() == 4 * 12 * super::ACCOUNTS,
            "private head size"
        );
        let floats = |bytes: &[u8]| {
            bytes
                .as_chunks::<4>()
                .0
                .iter()
                .copied()
                .map(f32::from_le_bytes)
                .collect::<Vec<_>>()
        };
        m.private = floats(&private);
        ensure!(
            raw.len() == 4 * (3 * H * (7 + H + 2) + N * (H + 1 + 32 * H))
                && m.code == code
                && m.templates.len() == N
                && m.golden.len() == N
                && m.sd.iter().all(|&x| x > 0.0)
                && m.init_depth > 0
                && m.scale > 0,
            "model dimensions"
        );
        m.params = floats(&raw);
        let mut state = State::default();
        for &x in &m.golden_input {
            m.step(&mut state, x);
        }
        let err = m
            .logits(&state, 0)
            .iter()
            .zip(&m.golden)
            .map(|(a, b)| (a - b).abs())
            .fold(0f32, f32::max);
        ensure!(err < 0.0002, "PyTorch/Rust mismatch: {err}");
        Ok(m)
    }

    pub fn observe(&self, state: &mut State, raw: [f32; 7]) {
        self.step(
            state,
            std::array::from_fn(|i| ((raw[i] - self.mean[i]) / self.sd[i]).clamp(-6., 6.)),
        );
    }

    fn step(&self, state: &mut State, x: [f32; 7]) {
        let (wi, p) = self.params.split_at(3 * H * 7);
        let (wh, p) = p.split_at(3 * H * H);
        let (bi, bh) = p.split_at(3 * H);
        let mut out = [0.; H];
        for i in 0..H {
            let a = |k: usize| dot(&wi[k * 7..], &x) + bi[k];
            let b = |k: usize| dot(&wh[k * H..], &state.0) + bh[k];
            let sigmoid = |v: f32| 1. / (1. + (-v).exp());
            let r = sigmoid(a(i) + b(i));
            let z = sigmoid(a(i + H) + b(i + H));
            let n = (a(i + 2 * H) + r * b(i + 2 * H)).tanh();
            out[i] = (1. - z) * n + z * state.0[i];
        }
        state.0 = out;
    }

    fn logits(&self, state: &State, head: usize) -> [f32; N] {
        let (w, p) = self.params[3 * H * (7 + H + 2)..].split_at(H * N);
        let (bias, adapters) = p.split_at(N);
        let a = &adapters[head * N * H..];
        std::array::from_fn(|i| bias[i] + dot(&w[i * H..], &state.0) + dot(&a[i * H..], &state.0))
    }

    pub fn decide(
        &self,
        state: &State,
        owner: usize,
        private: Option<[f32; 4]>,
        u: f32,
        sample: usize,
        temperature: f32,
    ) -> Action {
        let mut logits = self.logits(state, (owner - 1) % 32);
        if let Some(x) = private {
            let w = &self.private[(owner - 1) * 12..];
            let tilt: [f32; 3] = std::array::from_fn(|i| (0..4).map(|k| x[k] * w[k * 3 + i]).sum());
            for (i, logit) in logits.iter_mut().enumerate() {
                *logit += tilt[match i / 25 {
                    0..=3 => 0,
                    4 => 1,
                    _ => 2,
                }];
            }
        }
        let max = logits.iter().copied().fold(f32::NEG_INFINITY, f32::max);
        let mut sum = 0.;
        for (l, t) in logits.iter_mut().zip(&self.templates) {
            *l = if t.is_empty() {
                0.
            } else {
                ((*l - max) / temperature).exp()
            };
            sum += *l;
        }
        let mut point = u * sum;
        for (&l, t) in logits.iter().zip(&self.templates) {
            point -= l;
            if point < 0. && l > 0. {
                return t[sample % t.len()];
            }
        }
        [0; 5]
    }
}
