//! Wire job, parameter validation and conversion to ordinary-account rules.
use super::*;
use plans::{
    background::{Coupling, HistoryMode, Participation, Rule, VolumeClock},
    Policy,
};

#[derive(Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Job {
    pub(super) seed: u64,
    pub(super) retail: usize,
    pub(super) makers: usize,
    pub(super) private: bool,
    pub(super) background_bps: u32,
    pub(super) short: bool,
    pub(super) direction: i64,
    pub(super) dose: i64,
    pub(super) capital: i64,
    pub(super) warm: usize,
    #[serde(default)]
    pub(super) audit: bool,
    #[serde(default)]
    pub(super) idle_only: bool,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub(super) frontload: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) policy: Option<Policy>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub(super) plan_detail: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) execution: Option<Rule>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) timed_pct: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) deadline_ticks: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) clock_weights: Option<[u16; 4]>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) volume_clock: Option<VolumeClock>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub(super) rephase: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) burst_pct: Option<u16>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub(super) excess_only: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) supply_pct: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) display_pct: Option<u8>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub(super) paired: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) live_quotes: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) quote_floor: Option<u32>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) history: Option<HistoryMode>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) coupling: Option<Coupling>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) shock: Option<i64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) participation: Option<Participation>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub(super) retail_activity: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub(super) activity_response: Option<u32>,
}
impl Job {
    pub(super) fn old_pair(self) -> bool {
        self.paired && !self.execution.is_some_and(Rule::tasks)
    }
    pub(super) fn config(self) -> Result<Job5> {
        ensure!(
            self.volume_clock.is_none()
                || (self.participation == Some(Participation::Relative)
                    && self.coupling != Some(Coupling::Volume)),
            "new activity tape requires local relative scale"
        );
        ensure!(
            !self.rephase || self.volume_clock.is_some(),
            "rephasing needs a volume clock"
        );
        ensure!(
            self.burst_pct
                .is_none_or(|p| (1..=200).contains(&p) && self.volume_clock.is_some()),
            "extra demand needs a volume clock and a percentage from 1 to 200"
        );
        ensure!(
            !self.excess_only || self.burst_pct.is_some(),
            "excess-only needs an active burst scale"
        );
        ensure!(
            self.display_pct
                .is_none_or(|v| v <= 100 && self.volume_clock.is_some()),
            "display response requires a market clock and a percentage in 0..100"
        );
        ensure!(
            self.supply_pct
                .is_none_or(|v| v <= 100 && self.volume_clock.is_some()),
            "supply response requires a volume clock and 0..=100"
        );
        ensure!(
            self.clock_weights
                .is_none_or(|v| v.iter().all(|&n| n > 0) && self.policy == Some(Policy::Retrieval)),
            "positive clock weights require retrieval"
        );
        ensure!(
            self.deadline_ticks
                .is_none_or(|v| (1..=32).contains(&v) && self.execution.is_some_and(Rule::tasks)),
            "deadline ticks need task execution and must be in 1..=32"
        );
        ensure!(
            self.timed_pct
                .is_none_or(|v| v <= 100 && self.execution.is_some_and(Rule::tasks)),
            "timed share needs task execution and must be in 0..=100"
        );
        ensure!(
            self.quote_floor
                .is_none_or(|low| self.live_quotes.is_some_and(|high| low <= high)),
            "the minimum live cohort needs --live-quotes and cannot exceed it"
        );
        ensure!(
            self.activity_response.is_none_or(|n| (1..=4).contains(&n)),
            "activity response must be between 1 and 4"
        );
        ensure!(
            (!self.retail_activity && self.activity_response.is_none())
                || (self.policy == Some(Policy::Retrieval)
                    && self.retail >= N
                    && self.background_bps < 10_000),
            "retail activity requires mixed retrieval with ordinary participants"
        );
        ensure!(
            self.coupling.is_none()
                || matches!(self.history, Some(HistoryMode::Curve | HistoryMode::Follow)),
            "coupled retrieval needs a MACD history"
        );
        ensure!(
            self.coupling != Some(Coupling::Volume)
                || self.participation == Some(Participation::Relative),
            "a shared activity profile needs relative participation"
        );
        ensure!(
            self.participation.is_none() || self.policy == Some(Policy::Retrieval),
            "participation is a retrieval experiment"
        );
        ensure!(
            self.participation != Some(Participation::Relative) || self.history.is_some(),
            "relative participation requires a history mode"
        );
        ensure!(
            self.shock.is_none_or(|lots| (1..=100_000).contains(&lots)
                && self.policy == Some(Policy::Retrieval)
                && !self.paired),
            "shock requires unpaired retrieval and 1..100000 lots"
        );
        ensure!(
            (self.execution.is_none() && self.history.is_none())
                || self.policy == Some(Policy::Retrieval),
            "history and execution experiments require the retrieval policy"
        );
        ensure!(
            !self.paired || self.execution != Some(Rule::Eager),
            "use --paired with tasks for an eager control"
        );
        ensure!(
            !self.paired || (self.idle_only && self.execution.is_some()),
            "paired execution needs an idle-only treatment"
        );
        ensure!(
            self.live_quotes.is_none_or(|n| n <= 100
                && (self.makers > 0 || self.private)
                && self.policy == Some(Policy::Retrieval)),
            "live_quotes requires mixed retrieval and 0..100"
        );
        ensure!(
            !self.plan_detail || self.policy.is_some_and(Policy::ladder),
            "plan_detail requires a ladder policy"
        );
        ensure!(
            (self.retail == 0 && self.makers == 0 && !self.private
                || (N..=100000).contains(&self.retail) && self.retail.is_multiple_of(10))
                && self.makers <= 8
                && (self.makers * self.retail).is_multiple_of(N)
                && (1..=10000).contains(&self.background_bps)
                && matches!(self.direction, -1 | 1)
                && (1..=100000).contains(&self.dose)
                && (1..=10_000_000_000).contains(&self.capital)
                && (30..=10000).contains(&self.warm),
            "invalid horizon job"
        );
        let mut p = json!({"seed":self.seed,"population":self.retail.max(N),"minutes":480,
           "mixed":false,"market_pct":25,"life_seconds":16,"fixed":true,
           "line_prefix":1+self.seed%4,"line_quotes":"chart_protected"});
        if self.makers > 0 || self.private {
            p["acceptance"] = json!({"resilience":{"doses":[self.dose.max(3000),self.dose.max(3000)],
              "flow":{"makers_per_4000":self.makers,"stagger":self.makers>0,
              "budget_pct":if self.private {100}else{0},
              "exit":if self.private {"behavioral"}else{"off"}}}});
        }
        if let Some(pct) = self.live_quotes.filter(|_| !self.old_pair()) {
            p["acceptance"]["resilience"]["live_pct"] = json!(pct);
        }
        let cfg: Job5 = serde_json::from_value(p)?;
        cfg.validate()?;
        Ok(cfg)
    }
}
