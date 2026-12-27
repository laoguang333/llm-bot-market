//! Private, write-only diagnostics for one single-worker five-stock audit.
//! The normal build has neither this module nor the call or account field.
use super::*;
use std::fs::File;
use std::io::{self, BufWriter, Write};
use std::path::Path;
use std::sync::Mutex;

static TRACE: Mutex<Option<BufWriter<File>>> = Mutex::new(None);

pub fn start(path: &Path) -> io::Result<()> {
    let mut slot = TRACE.lock().unwrap();
    if slot.is_some() {
        return Err(io::Error::new(
            io::ErrorKind::AlreadyExists,
            "active motive audit",
        ));
    }
    *slot = Some(BufWriter::with_capacity(1 << 20, File::create_new(path)?));
    Ok(())
}

pub fn finish() -> io::Result<()> {
    TRACE
        .lock()
        .unwrap()
        .take()
        .expect("inactive audit")
        .flush()
}

impl Profile {
    // After defensive scaling and capital limits, before tolerance, exits,
    // staging and order submission. Never feed a logged value back to a bot.
    #[allow(clippy::too_many_arguments)]
    pub(super) fn record_motive(
        &self,
        o: &Observation,
        s: usize,
        prior: Signal,
        base: f64,
        score: f64,
        entry: f64,
        raw: Qty,
        target: Qty,
    ) {
        let role = match self.style {
            Carry => 0,
            Rotation => 1,
            Discount => 2,
            Trend => 4,
            Fade => 5,
            Flow => 7,
            _ => return,
        };
        let mut slot = TRACE.lock().unwrap();
        let Some(out) = slot.as_mut() else { return };
        let mut row = [0_u8; 52];
        row[..4].copy_from_slice(&o.tick.to_le_bytes());
        row[4..6].copy_from_slice(&u16::try_from(self.audit_account).unwrap().to_le_bytes());
        row[6] = u8::try_from(s).unwrap();
        row[7] = role;
        let power =
            o.account.buying_power / o.books[s].best_ask().unwrap_or(o.books[s].mark).max(1);
        for (field, value) in row[8..28].chunks_exact_mut(4).zip([
            o.account.shares[s],
            base.round() as Qty,
            target,
            raw,
            power.clamp(0, i32::MAX as i64),
        ]) {
            field.copy_from_slice(&i32::try_from(value).unwrap().to_le_bytes());
        }
        // Diagnostic rescoring at fixed state: remove only the trend term
        // from every candidate in the revised rotation ranking.
        let eligible = self.rights & (1 << s) != 0;
        let income_only = if self.style == Rotation && self.revised {
            let rank = self
                .state
                .iter()
                .map(|v| ((prior.income - v.income) / entry).clamp(-1., 1.))
                .sum::<f64>()
                / self.state.len() as f64;
            let value = 200. * rank + 0.35 * prior.income;
            if eligible {
                value
            } else {
                value.min(0.)
            }
        } else {
            0.
        };
        for (field, value) in row[28..48].chunks_exact_mut(4).zip([
            score,
            entry,
            prior.income,
            prior.trend(),
            income_only,
        ]) {
            field.copy_from_slice(&(value as f32).to_le_bytes());
        }
        row[48..].copy_from_slice(&[
            self.state[s].bias as u8,
            prior.bias as u8,
            self.defensive as u8,
            eligible as u8 | ((self.revised as u8) << 1),
        ]);
        out.write_all(&row).expect("writing private motive audit");
    }
}
