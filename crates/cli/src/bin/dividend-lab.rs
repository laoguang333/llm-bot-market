//! The live five-stock dividend market and its explicit research controls.
#[path = "dividend_lab/balances.rs"]
mod balances;
#[path = "dividend_lab/columnar.rs"]
mod columnar;
#[path = "dividend_lab/contest_metrics.rs"]
mod contest_metrics;
#[path = "dividend_lab/defense.rs"]
mod defense;
#[path = "dividend_lab/five.rs"]
mod five;
#[path = "dividend_lab/flows.rs"]
mod flows;
#[path = "dividend_lab/funds.rs"]
mod funds;
#[path = "dividend_lab/micro.rs"]
mod micro;
#[path = "dividend_lab/pressure.rs"]
mod pressure;
#[path = "dividend_lab/probe.rs"]
mod probe;
#[cfg(feature = "dividend-profit-audit")]
#[path = "dividend_lab/profit.rs"]
mod profit;
#[cfg(feature = "dividend-branch-audit")]
#[path = "dividend_lab/sell.rs"]
mod sell;
#[path = "dividend_lab/storage.rs"]
mod storage;
#[path = "dividend_lab/timing.rs"]
mod timing;
#[cfg(feature = "dividend-branch-audit")]
#[path = "dividend_lab/wave.rs"]
mod wave;
use anyhow::{bail, ensure, Context, Result};
use bots::dividend_lab::activity::Recorder;
use bots::dividend_lab::five::{strategy_slot, LearnQuotes, Succession, BASE_STYLES, STYLES};
use bots::dividend_lab::styles::{Adaptive, Assignment, Family};
use market::{
    dividend_lab::{self, contest, MAX_FIVE_TICKS},
    engine::Shared,
};
use std::{path::PathBuf, time::Instant};

#[cfg(feature = "dividend-branch-audit")]
#[derive(Clone, Copy, PartialEq)]
enum BranchStudy {
    Buy,
    Sell,
    Wave,
}

fn main() -> Result<()> {
    let mut scenario = None;
    let mut five = five::Options::default();
    let mut contest_round: Option<usize> = None;
    let mut league_mode = false;
    let mut founders = None;
    let mut amplitude = None;
    let mut league_order = None;
    let mut trial = None;
    let mut center = None;
    let mut contest_override = None;
    let mut world = false;
    let mut fund_size = None;
    let mut fund_rotation = 0;
    #[cfg(feature = "dividend-branch-audit")]
    let mut branch_study: Option<(PathBuf, BranchStudy)> = None;
    let mut fund_probe = None;
    let mut fund_intent = false;
    #[cfg(feature = "dividend-motive-audit")]
    let mut motive_audit = false;
    let mut frozen_world = false;
    let (mut classic, mut classic_trail, mut turtle_reset) = (None, None, None);
    let mut old_world = false;
    let mut second_world = false;
    let mut out = None;
    let mut audit = false;
    let mut storage = storage::Options::default();
    let mut full_tape = false;
    let mut balances = false;
    #[cfg(feature = "dividend-profit-audit")]
    let mut profit_study = false;
    #[cfg(feature = "dividend-profit-audit")]
    let mut rights_window = None;
    let mut watch_defense = false;
    let mut seed = None;
    let mut threads = None;
    let mut learners = None;
    let mut variant = String::from("base");
    let mut population = None;
    let mut trader_pct = None;
    let mut trend_share = None;
    let mut profit = None;
    let mut profit_from = None;
    let mut trail_pct = None;
    let mut immediate = false;
    let mut maker_pct = None;
    let mut attribution = false;
    let mut behavior = pressure::Options::default();
    let mut pressure_log = false;
    let mut inspect_stock = None;
    let mut book_window = None;
    let mut liquidity = false;
    let mut calendar_ticks = None;
    let mut intervention = None;
    let mut only_traders = None;
    let mut windows_only = false;
    let mut existing_stock = None;
    let mut profile_seed = None;
    let mut common_prices = false;
    let mut risk = true;
    let mut timing = timing::Options::default();
    let mut args = std::env::args().skip(1);
    while let Some(key) = args.next() {
        // Compare only the cumulative entrant assignment. Do not silently
        // mix it with a different market, legacy strategy or intervention.
        if !matches!(
            key.as_str(),
            "--five-world"
                | "--contest-round"
                | "--league"
                | "--founders"
                | "--league-order"
                | "--trial"
                | "--league-amplitude"
                | "--league-center"
                | "--ticks"
                | "--seed"
                | "--threads"
                | "--out"
                | "--output"
                | "--audit"
                | "--record-book"
                | "--compression"
                | "--purpose"
                | "--retention"
                | "--full-tape"
                | "--balances"
                | "--learners"
                | "--calendar-ticks"
                | "--growth-ticks"
        ) {
            contest_override.get_or_insert_with(|| key.clone());
        }
        let mut next = || {
            args.next()
                .with_context(|| format!("missing value for {key}"))
        };
        match key.as_str() {
            "--scenario" => scenario = Some(PathBuf::from(next()?)),
            "--five" => five.enabled = true,
            "--classic-pct" => classic = Some(next()?.parse()?),
            "--classic-trail-pct" => classic_trail = Some(next()?.parse()?),
            "--turtle-reset-pct" => turtle_reset = Some(next()?.parse()?),
            "--five-world-legacy" => frozen_world = true,
            "--five-world" => world = true,
            "--league" => {
                ensure!(contest_round.is_none(), "choose just one contest");
                contest_round = Some(next()?.parse()?);
                league_mode = true;
            }
            "--founders" => founders = Some(next()?.parse::<usize>()?),
            "--league-amplitude" => amplitude = Some(next()?.parse::<i32>()?),
            "--league-center" => center = Some(next()?.parse::<i32>()?),
            "--league-order" => league_order = Some(next()?),
            "--trial" => trial = Some(next()?.parse::<i64>()?),
            "--contest-round" => {
                ensure!(contest_round.is_none(), "choose one --contest-round");
                contest_round = Some(next()?.parse().context("--contest-round requires 0..20")?);
            }
            "--fund-size" => fund_size = Some(next()?.parse::<u32>()?),
            "--fund-probe" => fund_probe = Some(next()?),
            "--fund-intent" => fund_intent = true,
            #[cfg(feature = "dividend-motive-audit")]
            "--motive-audit" => motive_audit = true,
            #[cfg(feature = "dividend-branch-audit")]
            "--sell-study" | "--buy-study" | "--wave-study" => {
                ensure!(branch_study.is_none(), "one branch plan per run");
                let kind = match key.as_str() {
                    "--wave-study" => BranchStudy::Wave,
                    "--buy-study" => BranchStudy::Buy,
                    _ => BranchStudy::Sell,
                };
                branch_study = Some((next()?.into(), kind));
            }
            "--fund-rotation" => fund_rotation = next()?.parse::<usize>()?,
            "--five-world-v1" => old_world = true,
            "--five-world-v2" => second_world = true,
            "--dividend-divisor" => five.divisor = Some(next()?.parse()?),
            "--income-days" => five.income_days = Some(next()?.parse()?),
            "--entry-stock-pct" => five.stock_pct = Some(next()?.parse()?),
            "--hold-pct" => five.hold_pct = Some(next()?.parse()?),
            "--investor-pct" => five.investor_pct = Some(next()?.parse()?),
            "--sessions" => five.sessions = Some(timing::parse_sessions(&next()?)?),
            "--earnings-cycles" => five.earnings_cycles = true,
            "--reinvest-pct" => five.reinvest_pct = Some(next()?.parse()?),
            "--redeem-pct" => five.redeem_pct = Some(next()?.parse()?),
            "--balances" => balances = true,
            #[cfg(feature = "dividend-profit-audit")]
            "--rights-window" => rights_window = Some(next()?.parse::<u32>()?),
            #[cfg(feature = "dividend-profit-audit")]
            "--profit-study" => {
                profit_study = true;
                balances = true;
            }
            "--defense-study" => watch_defense = true,
            "--ticks" => five.ticks = Some(next()?.parse()?),
            "--rights" => {
                let arg = next()?;
                let (pct, tenure) = arg
                    .split_once(':')
                    .context("use --rights 60:12000 or --rights 60:0")?;
                five.rights = Some(dividend_lab::Rights {
                    pct: pct.parse()?,
                    tenure: tenure.parse()?,
                });
            }
            "--growth" => five.growth = Some(next()?),
            "--growth-ticks" => five.growth_ticks = Some(next()?.parse()?),
            "--growth-waves" => five.growth_waves = true,
            "--cycle" => five.cycle = true,
            "--pace-sales" => five.pace_sales = true,
            "--maker-reserve" => five.maker_reserve = true,
            "--maker-budget" => five.maker_budget = true,
            "--cash-rebid" => five.cash_rebid = true,
            "--entry-cash" => five.entry_cash = Some(next()?.parse()?),
            "--harvest-pct" => five.harvest_pct = Some(next()?.parse()?),
            "--rebate-pct" => five.rebate_pct = Some(next()?.parse()?),
            "--succession" => {
                five.succession = Some(match next()?.as_str() {
                    "inherit" => Succession::Inherit,
                    "lottery" => Succession::Lottery,
                    "merit" => Succession::Merit,
                    _ => bail!("--succession requires inherit|lottery|merit"),
                })
            }
            "--flat-centers" => five.flat = true,
            "--fixed-roster" => five.fixed = true,
            "--entry-risk" => five.entry_risk = true,
            "--unwind-pct" => five.unwind_pct = Some(next()?.parse()?),
            "--no-pairs" => five.no_pairs = true,
            "--ignore-pairs" => five.blind = true,
            "--legacy-quotes" => five.legacy = true,
            "--learn-quotes" => {
                five.learn = match next()?.as_str() {
                    "maker" => LearnQuotes::Maker,
                    "spread" => LearnQuotes::Spread,
                    "both" => LearnQuotes::Both,
                    "horizon" => LearnQuotes::Horizon,
                    _ => bail!("--learn-quotes requires maker|spread|both|horizon"),
                }
            }
            "--confirm-pct" => five.confirm_pct = Some(next()?.parse()?),
            "--short-trend-pct" => five.short_trend_pct = Some(next()?.parse()?),
            "--out" => out = Some(PathBuf::from(next()?)),
            "--seed" => seed = Some(next()?.parse::<u64>()?),
            "--threads" => threads = Some(next()?.parse::<usize>()?),
            "--learners" => learners = Some(next()?.parse::<usize>()?),
            "--variant" => variant = next()?,
            "--population" => population = Some(next()?),
            "--trader-pct" => trader_pct = Some(next()?.parse::<u32>()?),
            "--trend-share" => trend_share = Some(next()?.parse::<u32>()?),
            "--take-profit-bps" => profit = Some(next()?.parse::<u32>()?),
            "--take-profit-from" => profit_from = Some(next()?.parse::<u32>()?),
            "--trail-pct" => trail_pct = Some(next()?.parse::<u32>()?),
            "--immediate" => immediate = true,
            "--maker-pct" => maker_pct = Some(next()?.parse::<u32>()?),
            "--attribution" => attribution = true,
            "--pressure-log" => pressure_log = true,
            "--inspect-stock" => inspect_stock = Some(next()?),
            "--book-study" => book_window = Some(next()?),
            "--liquidity-audit" => liquidity = true,
            "--calendar-ticks" => calendar_ticks = Some(next()?.parse::<u32>()?),
            "--intervene" => intervention = Some(next()?),
            "--only-traders" => only_traders = Some(next()?),
            "--windows-only" => windows_only = true,
            "--holders-pct" => behavior.holders = Some(next()?.parse()?),
            "--freeze-locked" => behavior.freeze = true,
            "--release" => behavior.release = Some(next()?),
            "--release-from" => behavior.release_from = Some(next()?.parse()?),
            "--release-existing" => existing_stock = Some(next()?),
            "--release-premium-bps" => behavior.premium = Some(next()?.parse()?),
            "--rush-pct" => behavior.rush = Some(next()?.parse()?),
            "--rush-breakout" => behavior.breakout = true,
            "--rush-ioc" => behavior.ioc = true,
            "--rush-cap-bps" => behavior.cap_bps = Some(next()?.parse()?),
            "--rush-budget-pct" => behavior.budget_pct = Some(next()?.parse()?),
            "--rush-post-bps" => behavior.post_bps = Some(next()?.parse()?),
            "--rush-from" => behavior.rush_from = Some(next()?.parse()?),
            "--rush-exit" => behavior.exit = Some(next()?),
            "--rush-exit-from" => behavior.exit_from = Some(next()?.parse()?),
            "--rush-fast-pct" => behavior.fast_pct = Some(next()?.parse()?),
            "--profile-seed" => profile_seed = Some(next()?.parse::<u64>()?),
            "--common-prices" => common_prices = true,
            "--no-drawdown" => risk = false,
            "--activity" => timing.activity = Some(next()?),
            "--execution" => timing.execution = Some(next()?),
            "--window-min" => timing.min = Some(next()?.parse()?),
            "--window-max" => timing.max = Some(next()?.parse()?),
            "--clusters" => timing.clusters = Some(next()?.parse()?),
            "--activity-seed" => timing.seed = Some(next()?.parse()?),
            "--continuous-seats" => timing.continuous_seats = true,
            "--audit" => audit = true,
            "--output" => storage.output = Some(next()?),
            "--record-book" => storage.record_book = true,
            "--compression" => storage.compression = Some(next()?),
            "--purpose" => storage.purpose = next()?,
            "--retention" => storage.retention = Some(next()?),
            "--full-tape" => full_tape = true,
            "--version" | "-V" => {
                println!(
                    "dividend-lab {} {} branch_audit={} profit_audit={} reject_audit={}",
                    env!("CARGO_PKG_VERSION"),
                    env!("MARKET_VERSION"),
                    cfg!(feature = "dividend-branch-audit"),
                    cfg!(feature = "dividend-profit-audit"),
                    cfg!(feature = "dividend-reject-audit")
                );
                return Ok(());
            }
            "--help" | "-h" => {
                println!("Usage: dividend-lab --out NEW_DIR [--ticks N] [--learners N] [--threads N] [--seed N]");
                println!("Default preset: --five-world. For a short run use --ticks 2400 --learners 800 --threads 1.");
                println!("--contest-round 0..20 uses --threads 1, 4000 fixed equal accounts and a 600000-tick calendar. Round 0 is all private. A1..A10 replace 200 accounts each, A11..A20 replace 40 each.");
                println!("--league 20..150 [--founders 20] [--league-order shuffle|fixed] [--league-amplitude 38] [--league-center 25]. Eight accounts per new group.");
                println!("--output summary|market (default)|research|full|legacy. Market adds 5-tick Parquet OHLCV and net flows. Research adds account, roster and balance records. Full includes the book.");
                println!("--record-book adds a separate Parquet ledger at any modern level. Requires --five-world --threads 1. --audit independently checks correctness.");
                println!("--compression zstd (default)|none. --purpose TEXT and --retention LABEL are searchable metadata, never automatic deletion.");
                println!("--output legacy preserves the original JSON and binary research interface. Old specialized diagnostics imply legacy when no level is specified.");
                println!("Five-stock world: --five-world --out NEW_DIR [--ticks N] [--learners N]. Defaults to 600000 ticks, 4000 desks, rolling 60:12000 rights, S5=10 waves, trailing sales at 40%, merit succession, 3000 yuan per entrant, cash rebids and budgeted maker bids.");
                println!("World also enables --sessions 1200:120:70 (1080 open ticks per day) --earnings-cycles --dividend-divisor 10 --income-days 6 --entry-stock-pct 35 --hold-pct 35 --investor-pct 70. No pooled dividends. --five-world-v2 restores managed cash, --five-world-v1 restores the first preset.");
                println!("Five: --dividend-divisor 1..100 divides per-tick stock and pair payments. --income-days 0..20 sets the longest private valuation horizon (0 keeps the original short estimates). --entry-stock-pct 0..100 selects entrants bringing up to half of --entry-cash in new shares. --hold-pct 0..100 selects loss waiters. --investor-pct 0..100 allows personal profit withdrawals or limited top-ups.");
                println!("Five sessions: --sessions PERIOD:PAUSE:LIMITED_PCT. Last PAUSE ticks are quiet. Early, middle, late and flexible desks. Use multiples of 5. Fixed activity disables the preset calendar.");
                println!("Five income: --earnings-cycles enables demand, sector rotation and company reports. Default cycle without sessions is 1200 ticks.");
                println!("Five investors: --reinvest-pct 0..100 allocates this share of collected cash to rotating trading mandates next period. --redeem-pct 0..100 requests principal back from free cash. Pass --harvest-pct 0 to disable the preset transfers.");
                println!("Five stocks: --five --out NEW_DIR [--ticks N] [--flat-centers] [--fixed-roster | --unwind-pct 0..100] [--no-pairs | --ignore-pairs] [--legacy-quotes] [--confirm-pct 0..100]");
                println!("--five-world includes Turtle, SMA crossover, Bollinger and pairs by default. --classic-pct 0..100 sets the share of trend/fade desks (default 60 with sessions). --five-world-legacy replays the frozen dividend-lab-v2 roster.");
                println!("--classic-trail-pct 0..100 gives that percentage of new Turtle and SMA operators a 0.75 N trailing exit (live default 100).");
                println!("--turtle-reset-pct 0..100 selects trailing Turtles that need a close back to the 10/20-day mean before re-entry (live default 100).");
                println!("--five-world includes three public funds in session markets. --fund-size N sets each opening stake in ordinary accounts (default 30, 0 disables); --fund-rotation 0|1|2 rotates their order. --output legacy --audit saves fund_days.json.");
                println!("Five defaults: adaptive, 50% public, 30% holders, 50% breakout flow, 25 bps post, 25% of spread desks bilateral. --five alone loads the base controls. --scenario FILE selects a custom file without preset defaults.");
                #[cfg(feature = "dividend-profit-audit")]
                println!("Five diagnostics: --profit-study records actual tagged sales and fee-inclusive cost at disposal. Add --rights-window 12000 to compare the same switches under rolling and frozen rights.");
                println!("Five diagnostics: --balances samples ordinary cash, shares and membership every 50 personal ticks. Included in research, full and legacy audits.");
                println!("Book study only: --intervene no-profit:all:5340:5374 removes new tagged take-profit sell IOCs, preserving other actions.");
                println!("--fund-intent saves pre-trade rival estimates for post-run scoring. Requires active --five-world funds, --threads 1 and research/full output or a legacy audit. Use --calendar-ticks for prefixes.");
                #[cfg(feature = "dividend-motive-audit")]
                println!("--motive-audit records private directional targets before execution. Requires --audit --fund-intent --output legacy.");
                println!("Fund audit: --fund-probe hold, solo:tide|north|south or buy|sell|drop:S1:FIRST:LAST:CENTS_PER_FUND_OR_DROP_BPS. Requires --five-world --threads 1 --audit. Pulses require a short --calendar-ticks prefix. The dividend ramp uses this calendar unless --growth-ticks overrides it.");
                #[cfg(feature = "dividend-branch-audit")]
                println!("--sell-study PLAN.json or --buy-study PLAN.json runs independent V4 inventory or cash trials only with --five-world --audit --threads 1. Uses the historical --sessions 1200:240:70 calendar. --wave-study PLAN.json uses the current 1080-open-tick calendar.");
                println!("--liquidity-audit writes per-stock book changes and passive account IDs. Requires --five-world --audit --threads 1.");
                println!("--windows-only writes learner availability in windows.jsonl instead of running a game. Requires --five-world --audit with a full calendar.");
                println!("--only-traders 68.0,35.2 limits a five-world ordinary --intervene to those ACCOUNT.GENERATION pairs (zero-based).");
                println!("Five-world book study: --intervene no-cross-sell:fund_tide,fund_south:510910:511224 targets only new marketable orders. Use funds for all three desks.");
                println!("Five order-book audit: --audit --threads 1 --book-study S5:5200:5574 [--intervene keep-bid:maker:5340:5374]");
                println!("              --calendar-ticks N preserves activity during a short book audit. Use --growth-ticks N to preserve a long dividend ramp.");
                println!("Five capital: --cycle tracks investor cashflows, per-role fills and balances. --entry-cash 3000 (yuan), --harvest-pct 50 and --rebate-pct 50 imply --cycle.");
                println!("Five recruitment: --succession inherit|lottery|merit preserves dividend eligibility. Implies --cycle.");
                println!("Five rights: --rights 60:12000 gives each stock to 60% of the private pool for about 12000 personal ticks per spell. Use 60:0 to freeze the same initial rights. Omit for legacy universal private rights.");
                println!("Five growth: --growth-waves adds two long pauses and declines to the lift, with matched endpoints and mean before rounding.");
                println!("Five growth: --ticks 240000 --growth S5=10 ends at 10x the starting center. Match with --growth S5=1. --growth-ticks 60000 holds the final center from tick 57000 until market close. No price target.");
                println!("Five risk: --entry-risk always measures from operator entry, disabling staggered reviews.");
                println!("Five defense: --audit --defense-study follows actual inventory 30 and 90 personal ticks after risk triggers.");
                println!("Five risk: --pace-sales limits defensive sell size on thin visible bids, excluding mandatory exit orders.");
                println!("Five risk: --cash-rebid caps replacement bids by cash left after other buy reservations.");
                println!("Five risk: --maker-budget allocates available cash to unquoted books using each visible bid or mark plus fees.");
                println!("Five risk: --maker-reserve widens risk-increasing maker quotes by up to 25 bps as the inventory buffer falls.");
                println!("Five pricing: --learn-quotes maker|spread|both uses delayed observations after the desk's own passive fills.");
                println!("              --learn-quotes horizon scores only two-sided makers at 32-80 ticks in basis points.");
                println!("Five timing: --confirm-pct 55 uses tape confirmation for this % of discount and fade accounts. --short-trend-pct 70 limits exposure before rest on this % of trend accounts.");
                println!("dividend-lab --out NEW_DIR [--scenario FILE] [--seed N] [--threads N] [--learners N] [--audit] [--full-tape] [--variant base|quiet|instant|clear|equal-view|static|fixed|quiet-clear|chart-only|swap|memory|capital|yield|combined|rotate-base|rotate|samples|quiet-samples|clear-samples]");
                println!("Timing: --activity fixed|independent|clustered (default clustered) --execution rotate|follow (default follow for windows) --window-min 20 --window-max 80 --clusters 8 --activity-seed N --continuous-seats");
                println!("Population: --population classic|control|memory|mixed|adaptive (default adaptive) --trader-pct 0..99 (default 50 for five stocks) --profile-seed N --common-prices --no-drawdown");
                println!("Mixed/adaptive: --trend-share 0..100 (% of trend + fade, default 50) --attribution (full tape and matched counterparties)");
                println!("Five: --trail-pct 0..100 samples private adaptive desks without cost locks for trailing take-profit on whole positions.");
                println!("Adaptive: --take-profit-bps 0..10000 (default 150, 0 disables) --take-profit-from T --immediate --maker-pct 0..100 (% of spread desks, default 25)");
                println!("Adaptive loss aversion: --holders-pct 0..100 (carry, rotation, discount, trend, fade) --release hold|sell --release-from T --release-premium-bps 0..1000 --freeze-locked");
                println!("--release-existing NAME limits relief sales to already-qualified shares of one stock at the start of --release-from.");
                println!("Adaptive late entry: --rush-pct 0..100 (flow desks) --rush-post-bps 0..100 (0 IOC, positive GTC) --rush-breakout --rush-from T --rush-exit rotate|fast --rush-exit-from T");
                println!("Rush controls: --rush-cap-bps 100..600 (central premium over public mark, default 300) --rush-ioc (same bid, cancel remainder) --rush-budget-pct 1..200 (default 100)");
                println!("--rush-fast-pct 0..100 chooses a fixed subset of chasers in fast mode (default all). Other chasers rotate normally.");
                println!("--pressure-log samples the book and records cost events and actual fills. Implies --attribution. Both cohorts default to 0 percent.");
                println!("--inspect-stock NAME also follows each protected pool and the per-tick tape for one stock. Implies --pressure-log.");
                return Ok(());
            }
            _ => bail!("unknown option {key}"),
        }
    }
    // Only an explicit scenario or preset can bypass the live market.
    ensure!(
        league_mode
            || (founders.is_none()
                && amplitude.is_none()
                && center.is_none()
                && league_order.is_none()),
        "league options require --league"
    );
    let mut league = None;
    ensure!(
        trial.is_none()
            || (league_mode
                && contest_round.is_some_and(|r| r > 20)
                && trial.is_some_and(|t| (0..=2).contains(&t))),
        "trial 0..2 requires a new league entrant"
    );
    if let Some(round) = contest_round {
        if let Some(key) = contest_override {
            bail!("--contest-round cannot be combined with {key}");
        }
        ensure!(
            learners.is_none_or(|n| n == contest::ACCOUNTS),
            "contest requires 4000 accounts"
        );
        ensure!(
            calendar_ticks.is_none_or(|t| t == MAX_FIVE_TICKS)
                && five.growth_ticks.is_none_or(|t| t == MAX_FIVE_TICKS),
            "contest requires a 600000-tick calendar and growth path"
        );
        if league_mode {
            ensure!(
                (contest::ROUNDS..=contest::LEAGUE_MAX).contains(&round),
                "--league requires 20..150"
            );
            let spec = contest::League {
                founders: founders.unwrap_or(20),
                shuffle: match league_order.as_deref().unwrap_or("shuffle") {
                    "shuffle" => true,
                    "fixed" => false,
                    _ => bail!("invalid league order"),
                },
                order_seed: 0,
            };
            ensure!(
                (4..=120).contains(&spec.founders) && spec.founders.is_multiple_of(4),
                "invalid founder size"
            );
            league = Some(spec);
        } else {
            ensure!(round <= contest::ROUNDS, "--contest-round requires 0..20");
        }
        calendar_ticks = Some(MAX_FIVE_TICKS);
        trader_pct = Some(league.map_or_else(
            || contest::trader_pct(round),
            |l| (l.public_count(round) / 40) as u32,
        ));
        maker_pct = Some(0);
        fund_size = Some(0);
    }
    if !five.enabled && scenario.is_none() && !frozen_world && !old_world && !second_world {
        world = true;
    }
    ensure!(
        [world, frozen_world, old_world, second_world]
            .into_iter()
            .filter(|&v| v)
            .count()
            <= 1,
        "choose one five-world preset"
    );
    if world || frozen_world || old_world || second_world {
        five.world(&mut trail_pct);
    }
    five.revised = world;
    #[cfg(feature = "dividend-branch-audit")]
    if matches!(
        &branch_study,
        Some((_, BranchStudy::Buy | BranchStudy::Sell))
    ) && timing.activity.as_deref() != Some("fixed")
    {
        // These plans reference the original V4 tape in 960-open-tick time.
        five.sessions.get_or_insert(five::HISTORICAL_SESSION);
    }
    if world || frozen_world {
        five.open_world(timing.activity.as_deref() == Some("fixed"));
    } else if second_world {
        five.next_world(
            timing.activity.as_deref() == Some("fixed"),
            trader_pct != Some(0),
        );
    }
    five.live_strategies(
        contest_round.is_none() && trader_pct != Some(0),
        classic,
        classic_trail,
        turtle_reset,
    );
    if let Some(round) = contest_round {
        five.contest(round.min(contest::ROUNDS))?;
        for group in 21..=round {
            ensure!(
                bots::dividend_lab::contest::available(group),
                "A{group} is not registered"
            );
        }
        five.contest_round = Some(round);
    }
    timing.sessions = five.sessions;
    let special = attribution
        || pressure_log
        || inspect_stock.is_some()
        || watch_defense
        || book_window.is_some()
        || liquidity
        || windows_only
        || fund_probe.is_some();
    #[cfg(feature = "dividend-branch-audit")]
    let special = special || branch_study.is_some();
    // Preserve old JSON consumers even on older releases that do not parse
    // --output. A modern research run can opt into the same measurements.
    if storage.output.is_none() && std::env::var_os("DIVIDEND_LAB_OUTPUT").is_none() {
        if (balances || (fund_intent && audit)) && !storage.record_book {
            storage.output = Some("legacy".into());
        } else if balances || fund_intent {
            storage.output = Some("research".into());
        }
    }
    let output = storage.resolve(special)?;
    ensure!(
        !balances || output.details(),
        "--balances requires research, full or legacy output"
    );
    let log_audit = output.legacy() && audit; // legacy readers consume learning.csv, session.json and sale traces
    let dir = out.context("--out NEW_DIR required")?;
    let details = output.reports(&dir);
    let start = Instant::now();
    let path = five.path(scenario)?;
    let (mut cfg, mut settings) = dividend_lab::load(&path)?;
    let is_five = settings.five.is_some();
    ensure!(
        !balances || is_five,
        "--balances requires the five-stock scenario"
    );
    ensure!(
        !watch_defense || (is_five && audit),
        "--defense-study requires five stocks and --audit"
    );
    balances |= is_five && (log_audit || (output.details() && !output.legacy()));
    let population =
        population.unwrap_or_else(|| if is_five { "adaptive" } else { "mixed" }.into());
    five.configure(
        &mut cfg,
        &mut settings,
        &population,
        &mut behavior,
        &variant,
    )?;
    let cycle = settings.five.as_ref().is_some_and(|f| f.capital.is_some());
    balances |= cycle && output.details();
    ensure!(
        !cycle || book_window.is_none() || world,
        "only --five-world supports --book-study with capital"
    );
    if let Some(n) = threads {
        cfg.schedule.threads = n;
    }
    ensure!(
        contest_round.is_none() || cfg.schedule.threads == 1,
        "contest scoring requires --threads 1"
    );
    if let Some(n) = learners {
        let old: usize = cfg
            .bots
            .iter()
            .filter(|g| g.bot == "learner")
            .map(|g| g.count)
            .sum();
        ensure!(
            n > 0 && n <= 100_000 && old > 0 && old <= 100_000,
            "invalid learner population"
        );
        for g in cfg.bots.iter_mut().filter(|g| g.bot == "learner") {
            ensure!(
                (g.count * n).is_multiple_of(old),
                "--learners must preserve exact group ratios"
            );
            g.count = g.count * n / old;
        }
    }
    let multiple = fund_size.unwrap_or(
        if world && timing.sessions.is_some() && trader_pct != Some(0) {
            30
        } else {
            0
        },
    );
    ensure!(
        multiple == 0 || (world && timing.sessions.is_some()),
        "positive --fund-size needs --five-world with sessions"
    );
    funds::append(&mut cfg, multiple, fund_rotation)?;
    ensure!(
        !fund_intent || (multiple > 0 && output.details() && (!output.legacy() || audit) && cfg.schedule.threads == 1),
        "--fund-intent requires active funds, --threads 1 and research/full output or a legacy audit"
    );
    ensure!(
        !output.record_book || (world && cfg.schedule.threads == 1 && book_window.is_none()),
        "--record-book and --output full require --five-world --threads 1 without --book-study"
    );
    ensure!(
        !liquidity || (world && audit && cfg.schedule.threads == 1 && book_window.is_none()),
        "--liquidity-audit requires --five-world --audit --threads 1 without --book-study"
    );
    #[cfg(feature = "dividend-branch-audit")]
    if branch_study.is_some() {
        ensure!(
            world && audit && cfg.schedule.threads == 1 && multiple > 0
            && !fund_intent && fund_probe.is_none() && calendar_ticks.is_none()
            && book_window.is_none() && !liquidity && !windows_only
            && !attribution && !pressure_log && !watch_defense,
            "branch studies require an independent single-worker --five-world --audit with active funds"
        );
    }
    let predictions = fund_intent.then(funds::Predictions::default);
    #[cfg(feature = "dividend-motive-audit")]
    ensure!(
        !motive_audit || (audit && fund_intent && output.legacy()),
        "--motive-audit requires --audit --fund-intent --output legacy"
    );
    let seed = seed.unwrap_or(cfg.seed);
    if let Some(l) = &mut league {
        l.order_seed = seed ^ 0xa194_7bc2_3dde_77e1;
        l.fund(&mut cfg)?;
        let f = settings
            .five
            .as_mut()
            .context("league requires five stocks")?;
        f.league = Some(*l);
        if let Some(a) = amplitude {
            ensure!((18..=120).contains(&a), "league amplitude outside 18..120");
            f.regimes.as_mut().context("missing regimes")?.amplitude = a;
        }
        if let Some(c) = center {
            ensure!((10..=100).contains(&c), "league center outside 10..100");
            settings.centers.fill(c);
        }
    }
    ensure!(
        intervention.is_none() || book_window.is_some(),
        "--intervene requires --book-study"
    );
    ensure!(
        only_traders.is_none() || (world && intervention.is_some()),
        "--only-traders requires --five-world and --intervene"
    );
    ensure!(
        book_window.is_none() || (is_five && audit && population == "adaptive"),
        "--book-study requires --five --audit and adaptive participants"
    );
    ensure!(
        calendar_ticks.is_none_or(|n| {
            (contest_round.is_some() || book_window.is_some() || fund_intent || (fund_probe.is_some() && multiple > 0 && audit && cfg.schedule.threads == 1))
                && n >= cfg.ticks && n <= 600_000
        }),
        "--calendar-ticks requires a book or single-worker fund audit and ticks <= calendar <= 600000"
    );
    if let Some(calendar) = calendar_ticks {
        // Prefix experiments use the original calendar, including S5 growth.
        let market = settings.five.as_mut().unwrap();
        market.allow_book_prefix(calendar);
        if (fund_probe.is_some() || fund_intent) && market.growth.is_some() {
            market.growth_ticks.get_or_insert(calendar);
        }
    }
    let experiment = book_window
        .as_deref()
        .map(|spec| {
            micro::Plan::parse(&cfg, spec, intervention.as_deref(), only_traders.as_deref())
        })
        .transpose()?;
    cfg.schedule.check_interval = if audit { 200 } else { 0 };
    match variant.as_str() {
        "base" | "samples" => (),
        "quiet" | "quiet-samples" => settings.shocks.clear(),
        "instant" => {
            for e in &mut settings.shocks {
                e.lag = 0;
                e.ramp = 0;
            }
        }
        "clear" | "clear-samples" => {
            settings.noise = 0;
            settings.flat_noise = 0;
        }
        "equal-view" => settings.flat_noise = 0,
        "static" | "fixed" | "quiet-clear" => {
            settings.shocks.clear();
            settings.freeze_personal = variant != "quiet-clear";
            if variant != "static" {
                settings.noise = 0;
                settings.flat_noise = 0;
            }
        }
        "swap" => {
            for g in &mut cfg.bots {
                match g.bot.as_str() {
                    "oracle" => g.bot = "chart".into(),
                    "chart" => g.bot = "oracle".into(),
                    _ => (),
                }
            }
        }
        "rotate-base" => (),
        "capital" | "yield" | "combined" | "rotate" => {
            for g in &mut cfg.bots {
                if g.bot == "learner" {
                    g.params
                        .insert("value_inventory".into(), f64::from(variant != "yield"));
                    g.params
                        .insert("yield_hurdle".into(), f64::from(variant != "capital"));
                }
            }
        }
        "memory" => {
            for g in &mut cfg.bots {
                if g.bot == "learner" {
                    for (key, v) in [("every", 3.), ("lot", 8.), ("horizon", 550.)] {
                        g.params.insert(key.into(), v);
                    }
                }
            }
        }
        "chart-only" => {
            for g in &mut cfg.bots {
                if g.bot == "oracle" {
                    g.bot = "chart".into();
                }
            }
        }
        _ => bail!("unknown variant {variant}"),
    }
    if matches!(
        variant.as_str(),
        "samples" | "quiet-samples" | "clear-samples"
    ) {
        for g in cfg.bots.iter_mut().filter(|g| g.bot == "oracle") {
            g.params.insert("use_samples".into(), 1.);
        }
    }
    if matches!(variant.as_str(), "rotate" | "rotate-base") {
        ensure!(
            settings.rotation.is_none(),
            "scenario already has a rotation"
        );
        settings.rotation = Some(dividend_lab::Rotation {
            stock: "S6".into(),
            start: 2000,
            replace_ticks: 800,
        });
    }
    let learning = dividend_lab::LearningAudit::default();
    behavior.existing_stock = existing_stock
        .map(|name| {
            cfg.stocks
                .iter()
                .position(|s| s.name == name)
                .context("unknown recovery stock")
        })
        .transpose()?;
    let pressure = behavior.resolve(cfg.ticks)?;
    let inspect = inspect_stock
        .as_ref()
        .map(|name| {
            cfg.stocks
                .iter()
                .position(|s| s.name == *name)
                .context("unknown inspection stock")
        })
        .transpose()?;
    pressure_log |= inspect.is_some();
    ensure!(
        population == "adaptive" || (pressure.is_none() && !pressure_log),
        "pressure settings require --population adaptive"
    );
    pressure_log |= attribution && pressure.is_some();
    attribution |= pressure_log;
    ensure!(
        five.succession.unwrap_or_default() == Succession::Inherit || !attribution,
        "changing strategies use per-role fills instead of fixed-slot --attribution"
    );
    ensure!(
        population == "adaptive"
            || !(maker_pct.is_some() || immediate || profit.is_some() || profit_from.is_some()),
        "execution and profit options require --population adaptive"
    );
    ensure!(
        matches!(population.as_str(), "mixed" | "adaptive")
            || !(attribution || trend_share.is_some()),
        "trend-share and attribution require mixed or adaptive"
    );
    ensure!(
        trail_pct.is_none_or(|n| is_five && population == "adaptive" && n <= 100),
        "--trail-pct requires five adaptive stocks and 0..100"
    );
    let maker_pct = maker_pct.unwrap_or(if population == "adaptive" { 25 } else { 0 });
    let family = match population.as_str() {
        "classic" => {
            ensure!(
                trader_pct.unwrap_or(0) == 0
                    && profile_seed.is_none()
                    && !common_prices
                    && risk
                    && settings.pool.is_none(),
                "classic uses the historical population, no profile options"
            );
            None
        }
        "control" => Some(Family::Control),
        "memory" => Some(Family::Memory),
        "mixed" => Some(Family::Mixed),
        "adaptive" => {
            let opts = Adaptive {
                patient: !immediate,
                two_sided: maker_pct > 0,
                take_profit_bps: profit.unwrap_or(Adaptive::default().take_profit_bps),
                take_profit_from: profit_from.unwrap_or(0),
                trail_pct,
                pressure,
            };
            ensure!(
                opts.take_profit_bps <= 10_000
                    && opts.take_profit_from < cfg.ticks
                    && (opts.take_profit_bps != 0 || profit_from.is_none()),
                "invalid take-profit threshold or activation tick"
            );
            ensure!(
                cfg.rules.max_actions_per_tick >= if opts.two_sided { 4 } else { 2 },
                "insufficient action budget for adaptive replacement"
            );
            Some(Family::Adaptive(opts))
        }
        _ => bail!("unknown population {population}"),
    };
    let defaults = settings.pool.unwrap_or(dividend_lab::Pool {
        trader_pct: if is_five {
            50
        } else if matches!(family, Some(Family::Mixed | Family::Adaptive(_))) {
            40
        } else {
            0
        },
        seed: seed ^ 0x91d0_4e72_ced1_4b23,
        trend_share: 50,
        retire_shield: false,
    });
    let pool = dividend_lab::Pool {
        trader_pct: trader_pct.unwrap_or(defaults.trader_pct),
        seed: profile_seed.unwrap_or(defaults.seed),
        trend_share: trend_share.unwrap_or(defaults.trend_share),
        retire_shield: five.revised || defaults.retire_shield,
    };
    settings.pool = family.map(|_| pool);
    let members = settings.members(&cfg)?;
    let makers = members
        .as_ref()
        .map(|m| pool.makers(&cfg, m, maker_pct))
        .transpose()?;
    let count = cfg
        .bots
        .iter()
        .filter(|g| g.bot == "learner")
        .map(|g| g.count)
        .sum::<usize>();
    let mut classics = (five.classic_pct > 0)
        .then(|| pool.classics(&cfg, members.as_ref().unwrap(), five.classic_pct))
        .transpose()?;
    if let Some(desks) = &mut classics {
        five.include_both_styles(desks);
    }
    // Tiny or entirely private pools can contain no directional desks.
    if classic.is_none()
        && classic_trail.is_none()
        && turtle_reset.is_none()
        && classics
            .as_ref()
            .is_some_and(|list| !list.iter().any(Option::is_some))
    {
        classics = None;
        five.live_strategies(false, None, None, None);
    }
    let classic_role = |i: usize| {
        classics
            .as_ref()
            .and_then(|list| list[i])
            .map(|k| BASE_STYLES + k)
    };
    if let Some(list) = &classics {
        ensure!(
            list.iter().any(Option::is_some),
            "no classic desks selected, raise --learners, --trader-pct or --classic-pct"
        );
    }
    let roster = settings.five.as_ref().and_then(|v| v.turnover).map(|rule| {
        let mut prior = [0; STYLES.len()];
        for (i, member) in members.as_ref().unwrap().iter().enumerate() {
            if let Some(m) = member {
                let id = if let Some(id) = classic_role(i) {
                    id
                } else if makers.as_ref().unwrap()[i] {
                    8
                } else {
                    4 * usize::from(m.trading_only) + m.style_slot
                };
                prior[id] += 1;
            }
        }
        let mut roster = bots::dividend_lab::five::Roster::with_investors(
            rule,
            count,
            five.succession.unwrap_or_default(),
            prior,
            settings
                .five
                .as_ref()
                .and_then(|v| v.open_capital)
                .map(|r| (r.period, r.hold_pct)),
        );
        if !output.details() {
            std::sync::Arc::get_mut(&mut roster)
                .unwrap()
                .summarize_reviews();
        }
        roster
    });
    cfg.dividend_lab = Some(settings);
    let timing = timing.settings(
        seed,
        calendar_ticks.unwrap_or(cfg.ticks),
        cfg.bots.iter().map(|g| g.count).sum(),
    )?;
    if windows_only {
        ensure!(
            world
                && audit
                && calendar_ticks.is_none()
                && book_window.is_none()
                && fund_probe.is_none()
                && !liquidity,
            "--windows-only requires --five-world --audit without a prefix, probe or book study"
        );
        return timing::export_windows(&cfg, timing, &dir);
    }
    let trace = log_audit.then(|| {
        cfg.bots
            .iter()
            .take_while(|g| g.bot != "learner")
            .map(|g| g.count)
            .sum()
    });
    let ordinary = Recorder::recording(cfg.ticks, trace, calendar_ticks, output.details());
    let seats = Recorder::recording(cfg.ticks, None, calendar_ticks, output.details());
    let fund_probe = if let Some(spec) = fund_probe {
        ensure!(
            multiple > 0 && audit && cfg.schedule.threads == 1 && intervention.is_none(),
            "--fund-probe requires --five-world with active funds, --audit --threads 1 and no other intervention"
        );
        Some(probe::Probe::parse(
            &spec,
            &cfg,
            timing.sessions.context("fund probes need sessions")?,
            calendar_ticks.unwrap_or(cfg.ticks),
        )?)
    } else {
        None
    };
    let study = pressure_log.then(|| {
        pressure::Study::new(
            cfg.stocks.len(),
            cfg.ticks,
            members.as_ref().unwrap().len(),
            inspect,
        )
    });
    let flows = flows::Attribution::new(log_audit.then_some(&learning), study.as_ref());
    let role_flows = ((cycle || contest_round.is_some()) && (output.bars() || audit)).then(|| {
        dividend_lab::RoleFlows::new(
            members.as_ref().unwrap().len(),
            cfg.ticks,
            five.role_names(),
        )
    });
    let observe = balances || (is_five && audit) || role_flows.is_some() || output.record_book;
    let pairs = observe.then(|| cfg.rules(&[0; 5]).combos);
    let samples = pairs.as_ref().map(|rules| {
        let next: Option<&dyn market::engine::MatchObserver> = if attribution {
            Some(&flows)
        } else if log_audit {
            Some(&learning)
        } else {
            None
        };
        let mut samples = balances::Samples::new(cfg.ticks, rules, audit, next);
        samples.flows = role_flows.as_ref();
        samples.collect_balances = balances;
        samples.audit_log = log_audit;
        samples.classic_audit = audit && five.classic_pct > 0;
        #[cfg(feature = "dividend-profit-audit")]
        if profit_study {
            let people = cfg
                .bots
                .iter()
                .flat_map(|g| {
                    std::iter::repeat_n(
                        std::array::from_fn(|s| {
                            g.shares
                                .get(&cfg.stocks[s].name)
                                .copied()
                                .unwrap_or(g.shares_each)
                        }),
                        g.count,
                    )
                })
                .collect();
            samples.profits = Some(profit::Study::new(
                cfg.ticks,
                std::array::from_fn(|s| cfg.stocks[s].initial_price),
                people,
            ));
        }
        samples.defense =
            watch_defense.then(|| defense::Study::new(members.as_ref().unwrap().len()));
        samples
    });
    let book = experiment
        .as_ref()
        .map(|p| micro::Study::new(p, &cfg, samples.as_ref().unwrap()));
    let mut behavior = five.behavior();
    let daily = if five.classic_pct > 0 {
        let session = timing.sessions.context("--classic-pct needs sessions")?;
        let tape = dividend_lab::DailyTape::new(&cfg, session.period, session.closed)?;
        behavior.charts = Some(bots::dividend_lab::styles::Charts::new(tape.clone()));
        Some(tape)
    } else {
        None
    };
    let ledger;
    let scores;
    let mut shared = Shared::new_dividend_lab(&cfg, seed, &|name, start| {
        if let Some(group) =
            contest_round.and_then(|r| contest::member(r, league, start.account_index))
        {
            return bots::dividend_lab::contest::participant(
                group,
                start,
                timing,
                &ordinary,
                MAX_FIVE_TICKS,
                trial.filter(|_| Some(group) == contest_round),
            );
        }
        if let (Some(family), Some(m)) = (
            family,
            members.as_ref().and_then(|v| v[start.account_index]),
        ) {
            let family = if let Family::Adaptive(opts) = family {
                Family::Adaptive(Adaptive {
                    two_sided: makers.as_ref().unwrap()[start.account_index],
                    ..opts
                })
            } else {
                family
            };
            let assignment = Assignment {
                family,
                trading_only: m.trading_only,
                slot: classic_role(start.account_index).map_or(m.style_slot, strategy_slot),
                seed: pool.seed,
                common_prices,
                risk,
            };
            let log = study.as_ref().map(|x| &x.costs);
            return Some(if is_five {
                let bot = bots::dividend_lab::five::participant(
                    start,
                    timing,
                    &ordinary,
                    assignment,
                    behavior.clone(),
                    roster.as_ref(),
                    log,
                );
                if let Some(p) = &experiment {
                    p.wrap(bot, start.account_index)
                } else {
                    bot
                }
            } else {
                bots::dividend_lab::participant_with_log(start, timing, &ordinary, assignment, log)
            });
        }
        if dividend_lab::FUND_NAMES.contains(&name) {
            #[cfg(feature = "dividend-branch-audit")]
            if branch_study.is_some() {
                return bots::dividend_lab::funds::branch_seat(
                    name, start, timing, &seats, cfg.ticks,
                );
            }
            if let Some(decide) = fund_probe.and_then(|plan| plan.substitute(name)) {
                return bots::dividend_lab::funds::with_decision(
                    start,
                    timing,
                    &seats,
                    calendar_ticks.unwrap_or(cfg.ticks),
                    decide,
                );
            }
            return bots::dividend_lab::funds::seat(
                name,
                start,
                timing,
                &seats,
                calendar_ticks.unwrap_or(cfg.ticks),
                predictions.as_ref().map(|p| p.reporter(name)),
            )
            .map(|bot| match &experiment {
                Some(p) => p.wrap_fund(bot, name),
                None => bot,
            });
        }
        if five.revised && matches!(name, "chart" | "oracle") {
            return Some(bots::dividend_lab::research_seat(start, timing, &seats));
        }
        bots::dividend_lab::timed_factory(name, start, timing, &ordinary, &seats)
    })?;
    if contest_round.is_some() {
        // The engine stops at cfg.ticks, while participants see a full game.
        shared.rules.ticks_total = MAX_FIVE_TICKS;
    }
    if let Some(tape) = daily {
        tape.attach(&mut shared)?;
    }
    if audit {
        dividend_lab::enable_audit(&mut shared)?;
        if let Some(s) = timing.sessions {
            let shifts = timing::shifts(&ordinary, &seats);
            ensure!(shifts.len() == shared.n_accounts(), "missing shift");
            samples
                .as_ref()
                .unwrap()
                .shifts
                .set((s.period, shifts))
                .unwrap();
        }
        if log_audit {
            shared.observer = Some(&learning);
        }
    }
    if attribution {
        shared.observer = Some(&flows);
    } else if !audit && !full_tape && !output.record_book {
        dividend_lab::enable_compaction(&mut shared)?;
    }
    #[cfg(feature = "dividend-profit-audit")]
    if let Some(life) = rights_window {
        let study = samples
            .as_ref()
            .and_then(|s| s.profits.as_ref())
            .context("--rights-window requires --profit-study")?;
        study.reference(dividend_lab::rights_reference(&shared, seed, life)?);
    }
    if let Some(observer) = samples.as_ref() {
        shared.observer = Some(observer);
    }
    if let Some(observer) = book.as_ref() {
        shared.observer = Some(observer);
    }
    if let Some(parent) = dir.parent() {
        std::fs::create_dir_all(parent)?;
    }
    std::fs::create_dir(&dir).context("use a new output directory")?;
    ledger = if liquidity || output.record_book {
        Some(micro::liquidity::Audit::new(
            &dir,
            samples.as_ref().unwrap(),
            output.record_book.then_some(output.zstd),
            audit,
        )?)
    } else {
        None
    };
    if let Some(observer) = ledger.as_ref() {
        shared.observer = Some(observer);
    }
    scores = contest_round.map(|round| contest_metrics::Scores::new(&shared, round));
    if let Some(observer) = scores.as_ref() {
        shared.observer = Some(observer);
    }
    std::fs::copy(&path, dir.join("input.toml"))?;
    #[cfg(feature = "dividend-branch-audit")]
    if let Some((plan, kind)) = branch_study {
        let session = timing
            .sessions
            .context("branch study needs daily sessions")?;
        ensure!(
            (session.period, session.open_ticks())
                == (1200, if kind == BranchStudy::Wave { 1080 } else { 960 }),
            "wave requires 1080 open ticks, V4 plans require 960"
        );
        // No aggregate observer is allowed to mix different branches.
        shared.observer = None;
        let study = match kind {
            BranchStudy::Wave => wave::run,
            BranchStudy::Buy => sell::buy::run,
            BranchStudy::Sell => sell::run,
        };
        return study(
            &mut shared,
            roster.as_ref().context("missing roster")?,
            behavior.charts.as_deref().context("missing charts")?,
            &plan,
            &dir,
            seed,
        );
    }
    #[cfg(feature = "dividend-motive-audit")]
    if motive_audit {
        bots::dividend_lab::styles::motives::start(&dir.join("motives.bin"))?;
    }
    let run = shared.run()?;
    #[cfg(feature = "dividend-motive-audit")]
    if motive_audit {
        bots::dividend_lab::styles::motives::finish()?;
    }
    let elapsed = start.elapsed().as_secs_f64();
    let sessions = timing.sessions.map(|s| (s.period, s.closed));
    let (mut summary, bars) =
        dividend_lab::report_selected(&shared, &run, seed, details, role_flows.as_ref(), sessions)?;
    if let Some(scores) = scores.as_ref() {
        summary["contest_metrics"] = scores.report(&shared, &summary, &bars, sessions)?;
    }
    if output.legacy() {
        dividend_lab::write_legacy_bars(&cfg, &dir, &bars)?;
    } else if output.bars() {
        let names: Vec<_> = cfg.stocks.iter().map(|s| s.name.as_str()).collect();
        let roles = if role_flows.is_some() {
            five.role_names()
        } else {
            &[]
        };
        columnar::bars(&dir, &names, &bars, roles, output.details(), output.zstd)?;
    }
    drop(bars);
    if attribution {
        flows.save(
            &shared,
            members.as_ref().unwrap(),
            makers.as_ref().unwrap(),
            &dir,
        )?;
        summary["attribution"] = true.into();
        if let Some(study) = study.as_ref() {
            summary["pressure_log"] = true.into();
            let (holders, chasers, fast) = study.costs.counts();
            summary["cohorts"] =
                serde_json::json!({"holders":holders,"chasers":chasers,"fast":fast});
            if roster.is_some() {
                summary["cohort_basis"] = "operator starts, including successors".into();
            }
            if let Some(stock) = inspect_stock {
                summary["inspected_stock"] = stock.into();
            }
        }
    }
    if let Some(observer) = &book {
        observer.save(&shared, &dir)?;
        summary["book_study"] = serde_json::to_value(observer.plan)?;
    }
    if let Some(observer) = ledger.as_ref() {
        summary[if liquidity {
            "liquidity_audit"
        } else {
            "book_recording"
        }] = observer.finish_files(&shared, &dir)?;
    }
    if let Some(ticks) = calendar_ticks {
        summary["calendar_ticks"] = ticks.into();
    }
    if let Some(plan) = fund_probe {
        summary["fund_probe"] = serde_json::to_value(plan)?;
    }
    if multiple > 0 {
        funds::score(
            &mut summary,
            multiple,
            fund_rotation,
            timing.sessions.unwrap(),
            calendar_ticks.unwrap_or(cfg.ticks),
        )?;
        if audit {
            funds::audit(
                &shared,
                &summary,
                log_audit.then_some(dir.as_path()),
                timing.sessions.unwrap().period,
            )?;
        }
    }
    if let Some(p) = predictions {
        p.save(
            details.context("fund forecasts need research output")?,
            audit,
        )?;
    }
    drop(shared);
    drop(book);
    drop(ledger);
    if let Some(observer) = samples {
        if balances {
            observer.save(details.context("balances need research output")?)?;
            summary["balances_every"] = 50.into();
        }
        if watch_defense {
            summary["defense_horizons"] = serde_json::json!([30, 90]);
        }
        if audit {
            summary["unwind_audit"] = true.into();
            if observer.classic_audit {
                summary["classic_audit"] = true.into();
            }
        }
    }
    timing::save(&mut summary, details, timing, &ordinary, &seats, audit)?;
    if log_audit {
        learning.save(&dir)?;
    }
    summary["variant"] = variant.clone().into();
    summary["population"] = serde_json::json!({"name":population,"trader_pct":if family.is_some(){pool.trader_pct}else{0},"seed":family.map(|_|pool.seed),"common_prices":common_prices,"drawdown":risk});
    if let Some(Family::Adaptive(opts)) = family {
        summary["population"]["adaptive"] = serde_json::to_value(opts)?;
        summary["population"]["maker_pct"] = maker_pct.into();
    }
    if trend_share.is_some() || pool.trend_share != 50 || population == "adaptive" {
        summary["population"]["trend_share"] = pool.trend_share.into();
    }
    if is_five {
        five.save(&mut summary, details, roster.as_deref(), count, audit)?;
        if let Some(l) = league {
            summary["league"] = serde_json::json!(l);
            if let Some(t) = trial {
                summary["league"]["trial"] = t.into();
            }
            summary["population"]["trader_pct"] =
                (l.public_count(contest_round.unwrap()) as f64 / 40.0).into();
        }
    }
    let metadata = output.metadata(audit, liquidity);
    if output.legacy() {
        // Frozen checksums include every non-timing field of the old summary.
        // Keep provenance beside it so their normalized digest is unchanged.
        std::fs::write(
            dir.join("storage.json"),
            serde_json::to_vec_pretty(&metadata)?,
        )?;
    } else {
        summary["storage"] = metadata;
    }
    summary["through_match_seconds"] = elapsed.into();
    summary["through_report_seconds"] = start.elapsed().as_secs_f64().into();
    summary["args"] = serde_json::json!(std::env::args().skip(1).collect::<Vec<_>>());
    storage::publish(&dir, &summary)?;
    println!(
        "{} seed={} earners={} trades={} threads={} engine={:.3}s elapsed={:.3}s output={}",
        variant,
        seed,
        summary["earners"],
        summary["trades"],
        run.threads,
        run.wall_seconds,
        start.elapsed().as_secs_f64(),
        dir.display()
    );
    if world || frozen_world || old_world || second_world {
        five::print_world(&summary);
        if let Some(plan) = fund_probe {
            println!("大资金对照实验  {plan:?}");
        } else {
            funds::print(&summary);
        }
    }
    Ok(())
}
