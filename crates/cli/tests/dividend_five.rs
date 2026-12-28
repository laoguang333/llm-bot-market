//! Exercise the actual CLI, including the observer chain and compact tape.
use serde_json::Value;
use std::{fs, path::Path, process::Command, time::SystemTime};

fn run(out: &Path, flags: &[&str]) -> Value {
    // These tests compare the raw JSON ledgers, independent of the CLI storage default.
    let result = Command::new(env!("CARGO_BIN_EXE_dividend-lab"))
        .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
        .args([
            "--five",
            "--output",
            "legacy",
            "--learners",
            "40",
            "--threads",
            "1",
            "--ticks",
            "1250",
            "--seed",
            "552001",
        ])
        .args(flags)
        .arg("--out")
        .arg(out)
        .output()
        .unwrap();
    assert!(
        result.status.success(),
        "{}",
        String::from_utf8_lossy(&result.stderr)
    );
    serde_json::from_slice(&fs::read(out.join("summary.json")).unwrap()).unwrap()
}

#[test]
fn default_market_matches_the_live_five_stock_preset() {
    let root = std::env::temp_dir().join(format!("dividend-default-{}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let run_preset = |name: &str, extra: &[&str]| {
        let out = root.join(name);
        let status = Command::new(env!("CARGO_BIN_EXE_dividend-lab"))
            .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
            .args([
                "--threads",
                "1",
                "--ticks",
                "1200",
                "--learners",
                "40",
                "--seed",
                "552001",
            ])
            .args(["--output", "legacy", "--audit"])
            .args(extra)
            .arg("--out")
            .arg(&out)
            .output()
            .unwrap();
        assert!(
            status.status.success(),
            "{}",
            String::from_utf8_lossy(&status.stderr)
        );
        out
    };
    let default = run_preset("default", &[]);
    let live = run_preset("live", &["--five-world"]);
    let sessions: Value =
        serde_json::from_slice(&fs::read(live.join("sessions.json")).unwrap()).unwrap();
    assert_eq!(sessions["period"], 1200);
    assert_eq!(sessions["closed"], 120);
    for stock in sessions["bars"].as_array().unwrap() {
        assert_eq!(stock[0]["end"], 1080);
        assert_eq!(stock[0]["pause_trades"], 0);
        assert!(stock[0]["last_bar_end"].as_u64().is_none_or(|t| t < 1080));
    }
    for file in [
        "accounts.jsonl",
        "bars.json",
        "fund_days.json",
        "sessions.json",
        "rights.json",
    ] {
        assert!(
            fs::read(default.join(file)).unwrap() == fs::read(live.join(file)).unwrap(),
            "{file}"
        );
    }
    fs::remove_dir_all(root).unwrap();
}

#[test]
fn personal_clocks_and_ledgers_survive_audits_and_matched_controls() {
    let nonce = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let tmp = std::env::temp_dir().join(format!("dividend-five-{}-{nonce}", std::process::id()));
    fs::create_dir(&tmp).unwrap();
    let simple = tmp.join("simple");
    let audit = tmp.join("audit");
    let first = run(&simple, &[]);
    assert_eq!(first["audits"], 0);
    assert_eq!(first["audited_account_ticks"], 0);
    assert_eq!(first["stocks"].as_array().unwrap().len(), 5);
    assert_eq!(first["earners"], 20);
    assert_eq!(first["accounts"], 44);
    assert_eq!(first["roster"]["floor"], 32);
    assert!((32..40).contains(&first["roster"]["min_trading"].as_u64().unwrap()));
    assert!(first["roster"]["exits"].as_u64().unwrap() > 0);
    assert!(!simple.join("balances.json").exists());
    assert!(!simple.join("rejections.json").exists());
    assert!(!simple.join("unwind.json").exists());
    let other = run(&audit, &["--audit", "--full-tape", "--defense-study"]);
    // Six periodic checks, then one after draining all maker mail.
    assert_eq!(other["audits"], 7);
    assert_eq!(other["audited_account_ticks"], 44 * 1250);
    assert!(!simple.join("defense.jsonl").exists());
    assert_eq!(other["defense_horizons"], serde_json::json!([30, 90]));
    let tracking = fs::read_to_string(audit.join("defense.jsonl")).unwrap();
    assert!(!tracking.is_empty());
    for row in tracking.lines() {
        let e: Value = serde_json::from_str(row).unwrap();
        for (k, offset) in [30u64, 90].iter().enumerate() {
            let t = e["tick"].as_u64().unwrap() + offset;
            if t < 1250 {
                assert_eq!(e["later"][k]["tick"], t);
            } else {
                assert!(e["later"][k].is_null());
            }
        }
    }
    assert_eq!(other["balances_every"], 50);
    assert_eq!(other["unwind_audit"], true);
    let rejected = audit.join("rejections.json");
    assert_eq!(rejected.exists(), cfg!(feature = "dividend-reject-audit"));
    #[cfg(feature = "dividend-reject-audit")]
    {
        let trace: Vec<Value> = serde_json::from_slice(&fs::read(rejected).unwrap()).unwrap();
        let count: usize = trace
            .iter()
            .map(|row| row["rejected"].as_array().unwrap().len())
            .sum();
        let reported: u64 = other["groups"]
            .as_object()
            .unwrap()
            .values()
            .map(|g| g["rejects"].as_u64().unwrap())
            .sum();
        assert_eq!(count as u64, reported);
    }
    let sales: Vec<Value> =
        serde_json::from_slice(&fs::read(audit.join("unwind.json")).unwrap()).unwrap();
    assert!(!sales.is_empty());
    for row in sales {
        assert!(row["filled"].as_i64().unwrap() <= row["offered"].as_i64().unwrap());
        assert!(
            row["turnover_cents"].as_i64().unwrap()
                >= row["filled"].as_i64().unwrap() * row["limit"].as_i64().unwrap()
        );
    }
    assert_eq!(first["trades"], other["trades"]);
    for file in [
        "accounts.jsonl",
        "activity.json",
        "regimes.json",
        "bars.json",
        "roster.json",
    ] {
        assert!(
            fs::read(simple.join(file)).unwrap() == fs::read(audit.join(file)).unwrap(),
            "{file}"
        );
    }
    let control = tmp.join("control");
    let fixed = run(
        &control,
        &[
            "--balances",
            "--no-pairs",
            "--fixed-roster",
            "--flat-centers",
        ],
    );
    assert_eq!(fixed["roster"]["min_trading"], 40);
    assert_eq!(fixed["roster"]["stops"], 0);
    let paths: Value =
        serde_json::from_slice(&fs::read(control.join("regimes.json")).unwrap()).unwrap();
    assert!(paths["pairs"].as_array().unwrap().is_empty());
    assert!(paths["segments"]
        .as_array()
        .unwrap()
        .iter()
        .all(|r| r["from"] == r["to"]));
    let learning = tmp.join("learning");
    let checked = tmp.join("learning-audit");
    let learn = run(&learning, &["--learn-quotes", "both", "--balances"]);
    let inspected = run(&checked, &["--learn-quotes", "both", "--audit"]);
    let horizon = run(
        &tmp.join("horizon"),
        &["--learn-quotes", "horizon", "--audit"],
    );
    assert_eq!(horizon["population"]["learn_quotes"], "horizon");
    let reserve = run(&tmp.join("maker-reserve"), &["--maker-reserve", "--audit"]);
    assert_eq!(reserve["population"]["maker_reserve"], true);
    assert!(first["population"].get("maker_reserve").is_none());
    assert_eq!(learn["population"]["learn_quotes"], "both");
    assert!(first["population"].get("learn_quotes").is_none());
    assert_eq!(learn["trades"], inspected["trades"]);
    assert!(!learning.join("unwind.json").exists());
    for name in [
        "accounts.jsonl",
        "activity.json",
        "regimes.json",
        "bars.json",
        "roster.json",
        "balances.json",
    ] {
        assert!(
            fs::read(learning.join(name)).unwrap() == fs::read(checked.join(name)).unwrap(),
            "{name}"
        );
    }
    assert!(
        fs::read(simple.join("regimes.json")).unwrap()
            == fs::read(learning.join("regimes.json")).unwrap()
    );
    fs::remove_dir_all(tmp).unwrap();
}

#[test]
fn book_observer_preserves_the_path_and_filters_only_after_the_cut() {
    let nonce = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let tmp = std::env::temp_dir().join(format!("dividend-book-{}-{nonce}", std::process::id()));
    fs::create_dir(&tmp).unwrap();
    let base = tmp.join("base");
    let book = tmp.join("book");
    let controlled = tmp.join("controlled");
    run(&base, &["--audit"]);
    let flags = ["--audit", "--book-study", "S5:100:799"];
    let before = run(&book, &flags);
    let after = run(
        &controlled,
        &[
            flags[0],
            flags[1],
            flags[2],
            "--intervene",
            "join-ask,keep-bid:all:500:699",
        ],
    );
    assert_eq!(before["book_study"]["changed"], 0);
    assert!(after["book_study"]["changed"].as_u64().unwrap() > 0);
    for file in ["bars.json", "accounts.jsonl", "roster.json", "unwind.json"] {
        assert!(fs::read(base.join(file)).unwrap() == fs::read(book.join(file)).unwrap());
    }
    let read = |path: &Path| {
        serde_json::from_slice::<Value>(&fs::read(path.join("book.json")).unwrap()).unwrap()
    };
    let a = read(&book);
    let b = read(&controlled);
    let prefix = tmp.join("prefix");
    let shorter = run(
        &prefix,
        &[
            "--ticks",
            "1000",
            "--audit",
            "--book-study",
            "S5:100:799",
            "--calendar-ticks",
            "1250",
        ],
    );
    assert_eq!(shorter["calendar_ticks"], 1250);
    assert_eq!(shorter["ticks"], 1000);
    let replay = read(&prefix);
    for key in ["opening", "points", "events"] {
        assert!(a[key] == replay[key], "audit changed {key}");
    }
    let full = tmp.join("full-growth");
    let short = tmp.join("growth-prefix");
    let mut growth = flags.to_vec();
    growth.extend(["--growth", "S5=10"]);
    run(&full, &growth);
    growth.extend([
        "--ticks",
        "1000",
        "--calendar-ticks",
        "1250",
        "--growth-ticks",
        "1250",
    ]);
    let partial = run(&short, &growth);
    assert_eq!(partial["settings"]["five"]["growth_ticks"], 1250);
    let (full_book, short_book) = (read(&full), read(&short));
    for key in ["opening", "points", "events"] {
        assert!(
            full_book[key] == short_book[key],
            "growth prefix changed {key}"
        );
    }
    assert_eq!(a["opening"], b["opening"]);
    assert_eq!(a["points"].as_array().unwrap().len(), 700);
    assert!(a["points"].as_array().unwrap()[..400] == b["points"].as_array().unwrap()[..400]);
    assert_ne!(a["points"][699]["prefix"], b["points"][699]["prefix"]);
    fs::remove_dir_all(tmp).unwrap();
}

#[test]
fn capital_is_role_neutral_and_only_installed_on_entry() {
    let nonce = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let tmp = std::env::temp_dir().join(format!("dividend-cycle-{}-{nonce}", std::process::id()));
    fs::create_dir(&tmp).unwrap();
    let raw = tmp.join("raw");
    let measured = tmp.join("measured");
    let a = run(&raw, &[]);
    let b = run(&measured, &["--cycle"]);
    for key in ["trades", "treasury", "stocks", "roster", "activity"] {
        assert_eq!(a[key], b[key], "{key}");
    }
    let flags = [
        "--ticks",
        "6500",
        "--growth",
        "S5=10",
        "--succession",
        "merit",
        "--entry-cash",
        "3000",
        "--harvest-pct",
        "50",
        "--rebate-pct",
        "37",
        "--cash-rebid",
    ];
    let ordinary = tmp.join("ordinary");
    let audited = tmp.join("audited");
    let trial = run(&ordinary, &flags);
    let mut checked = flags.to_vec();
    checked.push("--audit");
    let check = run(&audited, &checked);
    assert_eq!(trial["trades"], check["trades"]);
    assert_eq!(trial["population"]["succession"], "merit");
    assert_eq!(trial["population"]["cash_rebid"], true);
    assert!(a["population"].get("cash_rebid").is_none());
    assert!(trial["roster"]["entries"].as_u64().unwrap() > 0);
    for file in [
        "accounts.jsonl",
        "activity.json",
        "regimes.json",
        "bars.json",
        "roster.json",
        "balances.json",
    ] {
        assert!(
            fs::read(ordinary.join(file)).unwrap() == fs::read(audited.join(file)).unwrap(),
            "{file}"
        );
    }
    let mut deposits = 0;
    let mut total = 0;
    for row in fs::read_to_string(ordinary.join("accounts.jsonl"))
        .unwrap()
        .lines()
    {
        let p: Value = serde_json::from_str(row).unwrap();
        let f = &p["statement"];
        let d = f["deposited"].as_i64().unwrap();
        let w = f["withdrawn"].as_i64().unwrap();
        let r = f["rebates"].as_i64().unwrap();
        let gen = p["policy"]["tenure"]["generation"].as_i64().unwrap_or(0);
        assert_eq!(d, gen * 300_000);
        assert_eq!(r, p["fees"].as_i64().unwrap() * 37 / 100);
        assert_eq!(p["adjusted"], p["marked"].as_i64().unwrap() + w - d);
        if !p["eligible"].as_bool().unwrap() {
            assert_eq!(w, 0);
        }
        deposits += d;
        total += p["cash_change"].as_i64().unwrap();
    }
    assert_eq!(
        deposits,
        trial["roster"]["entries"].as_i64().unwrap() * 300_000
    );
    assert_eq!(total, -trial["treasury"].as_i64().unwrap());
    let events: Value =
        serde_json::from_slice(&fs::read(ordinary.join("roster.json")).unwrap()).unwrap();
    for e in events["events"].as_array().unwrap() {
        let t = e["tick"].as_u64().unwrap();
        if e["kind"] == "entry" {
            assert_eq!(e["draw"]["cutoff"], t.saturating_sub(64) / 5000 * 5000);
        }
    }
    fs::remove_dir_all(tmp).unwrap();
}

#[test]
fn sampled_forecasts_do_not_change_matching_or_cross_session_breaks() {
    let nonce = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let root = std::env::temp_dir().join(format!("dividend-intent-{}-{nonce}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let normal = root.join("normal");
    let observed = root.join("observed");
    let mut flags = vec![
        "--five-world",
        "--audit",
        "--ticks",
        "3600",
        "--fund-rotation",
        "2",
    ];
    let a = run(&normal, &flags);
    flags.push("--fund-intent");
    let b = run(&observed, &flags);
    assert_eq!(a["funds"], b["funds"]);
    assert!(!normal.join("fund_forecasts.json").exists());
    for file in [
        "accounts.jsonl",
        "bars.json",
        "fund_days.json",
        "sessions.json",
    ] {
        assert!(
            fs::read(normal.join(file)).unwrap() == fs::read(observed.join(file)).unwrap(),
            "{file}"
        );
    }
    let reports: Value =
        serde_json::from_slice(&fs::read(observed.join("fund_forecasts.json")).unwrap()).unwrap();
    assert_eq!(reports["order"], a["funds"]["flow_order"]);
    assert_eq!(reports["delay"], 5);
    assert_eq!(reports["horizon"], 40);
    for (i, name) in reports["order"].as_array().unwrap().iter().enumerate() {
        let data = reports["samples"][name.as_str().unwrap()]
            .as_array()
            .unwrap();
        assert!(data.len() > 40);
        assert_eq!(data[0][0], 0);
        assert!(data.iter().any(|r| r[0].as_u64().unwrap() % 1200 >= 960));
        for row in data {
            let t = row[0].as_u64().unwrap();
            assert_eq!(t % 40, 0);
            assert!(t % 1200 + 45 <= 1080);
            assert_eq!(row[1].as_array().unwrap().len(), 3);
            assert!(row[1][i]
                .as_array()
                .unwrap()
                .iter()
                .all(|v| v.as_f64() == Some(0.)));
        }
    }
    let trial = root.join("trial");
    flags.extend(["--calendar-ticks", "600000"]);
    let c = run(&trial, &flags);
    assert_eq!(c["calendar_ticks"], 600000);
    assert!(c["funds"]["standings"]
        .as_array()
        .unwrap()
        .iter()
        .all(|g| g["complete"] == false));
    fs::remove_dir_all(root).unwrap();
}

#[test]
fn solo_keeps_the_other_two_funds_at_their_opening_baskets() {
    let nonce = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let root = std::env::temp_dir().join(format!("dividend-solo-{}-{nonce}", std::process::id()));
    fs::create_dir(&root).unwrap();
    for (i, who) in ["tide", "north", "south"].iter().enumerate() {
        let spec = format!("solo:{who}");
        let name = format!("fund_{who}");
        let out = root.join(who);
        let report = run(
            &out,
            &[
                "--five-world",
                "--audit",
                "--ticks",
                "3600",
                "--fund-size",
                "5",
                "--fund-rotation",
                &i.to_string(),
                "--fund-probe",
                &spec,
            ],
        );
        assert_eq!(report["fund_probe"]["solo"], name);
        let seats = report["funds"]["accounts"].as_array().unwrap();
        assert_eq!(seats.len(), 3);
        for a in seats {
            if a["group"] == name {
                assert!(a["trades"].as_u64().unwrap() > 0);
            } else {
                assert_eq!(a["trades"], 0);
                assert_eq!(a["residual_abs_shares"], 0);
                assert_eq!(a["excess"], 0);
            }
        }
    }
    fs::remove_dir_all(root).unwrap();
}

#[test]
fn pulse_probes_only_trade_one_stock_in_a_matched_audited_prefix() {
    let nonce = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let root = std::env::temp_dir().join(format!("dividend-pulse-{}-{nonce}", std::process::id()));
    fs::create_dir(&root).unwrap();
    let experiment = |mode: &str, spec: &str, duration: &str| {
        let out = root.join(mode);
        let result = run(
            &out,
            &[
                "--five-world",
                "--audit",
                "--fund-size",
                "5",
                "--ticks",
                duration,
                "--calendar-ticks",
                "12000",
                "--fund-probe",
                spec,
            ],
        );
        assert_eq!(result["calendar_ticks"], 12000);
        assert_eq!(result["settings"]["five"]["growth_ticks"], 12000);
        for rank in result["funds"]["standings"].as_array().unwrap() {
            assert!(rank["rank"].is_null() && rank["score"].is_null());
        }
        let bars: Value =
            serde_json::from_slice(&fs::read(out.join("bars.json")).unwrap()).unwrap();
        (result, bars)
    };
    let (base, regular) = experiment("hold", "hold", "2400");
    let (_, extended) = experiment("extended", "hold", "3600");
    for (stock, rows) in regular["bars"].as_array().unwrap().iter().enumerate() {
        let prefix = rows.as_array().unwrap();
        assert_eq!(
            prefix.as_slice(),
            &extended["bars"][stock].as_array().unwrap()[..prefix.len()]
        );
    }
    assert_eq!(base["fund_probe"], "hold");
    for a in base["funds"]["accounts"].as_array().unwrap() {
        assert_eq!(a["excess"], 0);
        assert_eq!(a["trades"], 0);
        assert_eq!(a["residual_abs_shares"], 0);
    }
    for (mode, amount, sign) in [
        ("buy", 60_000, 1_i64),
        ("sell", 60_000, -1),
        ("drop", 500, -1),
    ] {
        let (test, bars) = experiment(mode, &format!("{mode}:S3:200:359:{amount}"), "2400");
        assert_eq!(test["fund_probe"]["pulse"]["stock"], 2);
        assert_eq!(test["fund_probe"]["pulse"]["order"], mode);
        for f in ["regimes.json", "rights.json", "shifts.json"] {
            assert_eq!(
                fs::read(root.join(mode).join(f)).unwrap(),
                fs::read(root.join("hold").join(f)).unwrap()
            );
        }
        let mut volume = 0;
        for (stock, rows) in bars["bars"].as_array().unwrap().iter().enumerate() {
            for (k, b) in rows.as_array().unwrap().iter().enumerate() {
                let end = b["end"].as_u64().unwrap();
                if end < 200 {
                    assert_eq!(b, &regular["bars"][stock][k]);
                }
                if let Some(fills) = b["net_funds"].as_array() {
                    for f in fills {
                        let qty = f.as_i64().unwrap() * sign;
                        if qty != 0 {
                            assert!(stock == 2 && (200..=359).contains(&end) && qty > 0);
                            volume += qty;
                        }
                    }
                }
            }
        }
        assert!(volume > 0);
        let ledger: Value =
            serde_json::from_slice(&fs::read(root.join(mode).join("fund_days.json")).unwrap())
                .unwrap();
        let mut confirmed = 0;
        for days in ledger.as_object().unwrap().values() {
            let mut cash = 0;
            for day in days.as_array().unwrap() {
                for row in day.as_array().unwrap() {
                    confirmed +=
                        row["buy_qty"].as_i64().unwrap() + row["sell_qty"].as_i64().unwrap();
                    cash += row["bought"].as_i64().unwrap() + row["sold"].as_i64().unwrap();
                }
            }
            assert!(mode == "drop" || cash <= amount);
        }
        assert_eq!(volume, confirmed);
    }
    fs::remove_dir_all(root).unwrap();
}

#[test]
fn reject_invalid_growth_and_conflicting_fixed_membership() {
    let custom = "crates/market/tests/fixtures/dividend-lab.toml";
    for (i, flags) in [
        vec![
            "--five",
            "--audit",
            "--book-study",
            "S5:100:799",
            "--intervene",
            "keep-bid,skip-replace:all:200:300",
        ],
        vec!["--five", "--defense-study"],
        vec!["--scenario", custom, "--cash-rebid"],
        vec!["--five", "--calendar-ticks", "240000"],
        vec![
            "--five",
            "--audit",
            "--book-study",
            "S5:100:799",
            "--calendar-ticks",
            "100",
        ],
        vec!["--five", "--entry-cash", "10001"],
        vec!["--five-world", "--dividend-divisor", "0"],
        vec!["--five-world", "--dividend-divisor", "101"],
        vec!["--five-world", "--entry-stock-pct", "101"],
        vec!["--five-world", "--hold-pct", "101"],
        vec!["--five-world", "--classic-pct", "101"],
        vec!["--five-world", "--fund-intent"],
        vec!["--five-world", "--audit", "--threads", "2", "--fund-intent"],
        vec![
            "--five-world",
            "--audit",
            "--fund-size",
            "0",
            "--fund-intent",
        ],
        vec!["--five-world", "--fund-probe", "hold"],
        vec!["--five-world", "--audit", "--fund-probe", "solo:oracle"],
        vec!["--five-world", "--audit", "--fund-probe", "solo:"],
        vec![
            "--five-world",
            "--audit",
            "--fund-size",
            "0",
            "--fund-probe",
            "hold",
        ],
        vec![
            "--five-world",
            "--audit",
            "--fund-probe",
            "buy:S1:200:359:60000",
        ],
        vec![
            "--five-world",
            "--audit",
            "--calendar-ticks",
            "600000",
            "--fund-probe",
            "buy:S6:200:359:60000",
        ],
        vec![
            "--five-world",
            "--audit",
            "--calendar-ticks",
            "600000",
            "--fund-probe",
            "buy:S1:200:359:0",
        ],
        vec![
            "--five-world",
            "--audit",
            "--calendar-ticks",
            "600000",
            "--fund-probe",
            "sell:S1:200:1080:10000",
        ],
        vec![
            "--five-world",
            "--audit",
            "--calendar-ticks",
            "600000",
            "--fund-probe",
            "drop:S1:200:359:10000",
        ],
        vec!["--scenario", custom, "--fund-size", "30"],
        vec!["--five-world", "--fund-rotation", "3"],
        vec!["--five-world", "--fund-size", "0", "--fund-rotation", "1"],
        vec!["--five-world", "--fund-size", "4294967295"],
        vec![
            "--five-world",
            "--classic-pct",
            "0",
            "--classic-trail-pct",
            "50",
        ],
        vec![
            "--five-world",
            "--classic-pct",
            "60",
            "--classic-trail-pct",
            "0",
            "--turtle-reset-pct",
            "100",
        ],
        vec![
            "--five-world",
            "--classic-pct",
            "50",
            "--classic-trail-pct",
            "101",
        ],
        vec!["--five-world", "--trader-pct", "0", "--classic-pct", "50"],
        vec!["--five", "--classic-pct", "60"],
        vec![
            "--five-world",
            "--sessions",
            "100:0:50",
            "--classic-pct",
            "60",
        ],
        vec!["--five-world", "--investor-pct", "101"],
        vec!["--five-world", "--five-world-v2"],
        vec!["--five", "--entry-stock-pct", "50", "--harvest-pct", "10"],
        vec![
            "--five",
            "--audit",
            "--book-study",
            "S5:100:799",
            "--growth",
            "S5=10",
            "--calendar-ticks",
            "7000",
            "--growth-ticks",
            "7001",
        ],
        vec!["--five", "--growth-ticks", "400"],
        vec!["--five", "--growth", "S5=1", "--growth-ticks", "99"],
        vec!["--five", "--growth", "S5=10", "--growth-ticks", "6001"],
        vec!["--scenario", custom, "--growth-ticks", "500"],
        vec!["--five", "--growth", "S6=10"],
        vec!["--five", "--growth", "S5=11"],
        vec!["--five", "--flat-centers", "--growth", "S5=10"],
        vec!["--five", "--fixed-roster", "--cycle"],
        vec!["--five", "--entry-risk", "--succession", "merit"],
        vec!["--five", "--attribution", "--succession", "lottery"],
        vec!["--five", "--harvest-pct", "101"],
        vec!["--five", "--rebate-pct", "101"],
        vec!["--scenario", custom, "--cycle"],
    ]
    .iter()
    .enumerate()
    {
        let dst = std::env::temp_dir().join(format!("reject-five-{}-{i}", std::process::id()));
        let out = Command::new(env!("CARGO_BIN_EXE_dividend-lab"))
            .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
            .args(["--learners", "40", "--threads", "1", "--output", "legacy"])
            .args(flags)
            .arg("--out")
            .arg(&dst)
            .output()
            .unwrap();
        assert!(
            !out.status.success() && !dst.exists(),
            "invalid options accepted {flags:?}"
        );
    }
}

#[test]
fn live_preset_recruits_daily_strategies_without_reviving_retired_desks() {
    let tmp = std::env::temp_dir().join(format!("live-five-{}", std::process::id()));
    fs::create_dir(&tmp).unwrap();
    let current = tmp.join("current");
    let opts = [
        "--five-world",
        "--learners",
        "128",
        "--sessions",
        "100:20:70",
        "--ticks",
        "8500",
    ];
    let live = run(&current, &opts);
    let p = &live["population"];
    assert_eq!(p["classic_pct"], 60);
    assert_eq!(p["classic_trail_pct"], 100);
    assert_eq!(p["turtle_reset_pct"], 100);
    assert_eq!(p["retired_roles"], serde_json::json!(["shield"]));
    assert!(live["groups"].get("shield").is_none());
    let log: Value =
        serde_json::from_slice(&fs::read(current.join("roster.json")).unwrap()).unwrap();
    assert!(log["events"]
        .as_array()
        .unwrap()
        .iter()
        .all(|e| e["group"] != "shield"));
    for name in ["turtle", "sma", "bollinger", "pairs"] {
        assert!(
            live["groups"][name]["count"].as_u64().unwrap() > 0,
            "{name}"
        );
    }
    let mut legacy = opts;
    legacy[0] = "--five-world-legacy";
    let old = run(&tmp.join("frozen"), &legacy);
    assert!(old["groups"]["shield"]["count"].as_u64().unwrap() > 0);
    assert!(old["groups"].get("turtle").is_none());
    assert_eq!(live["earners"], old["earners"]);
    assert!(old.get("funds").is_none());
    let read_rights = |path: &Path| -> Value {
        serde_json::from_slice(&fs::read(path.join("rights.json")).unwrap()).unwrap()
    };
    let mut rights = read_rights(&current);
    // The original accounts keep their original entitlements and swaps.
    for _ in 0..3 {
        assert_eq!(
            rights["initial"].as_array_mut().unwrap().pop(),
            Some(0.into())
        );
    }
    assert_eq!(rights, read_rights(&tmp.join("frozen")));
    let mut without = opts.to_vec();
    without.extend(["--fund-size", "0"]);
    let plain = run(&tmp.join("no-funds"), &without);
    assert!(plain.get("funds").is_none());
    assert_eq!(plain["accounts"], old["accounts"]);
    assert_eq!(rights, read_rights(&tmp.join("no-funds")));
    fs::remove_dir_all(tmp).unwrap();
}

#[test]
fn daily_strategies_read_the_same_closes_with_full_and_compacted_tapes() {
    let nonce = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let tmp = std::env::temp_dir().join(format!("classic-five-{}-{nonce}", std::process::id()));
    fs::create_dir(&tmp).unwrap();
    let regular = tmp.join("regular");
    let checked = tmp.join("checked");
    let mut args = vec![
        "--five-world",
        "--learners",
        "80",
        "--ticks",
        "6500",
        "--sessions",
        "100:20:70",
        "--classic-pct",
        "100",
        "--classic-trail-pct",
        "50",
        "--turtle-reset-pct",
        "50",
    ];
    let s = run(&regular, &args);
    args.push("--audit");
    let audited = run(&checked, &args);
    assert!(s["archived_trades"].as_u64().unwrap() > 0);
    assert_eq!(s["population"]["role_order"].as_array().unwrap().len(), 13);
    assert_eq!(s["population"]["classic_trail_pct"], 50);
    assert_eq!(s["population"]["turtle_reset_pct"], 50);
    assert_eq!(s["accounts"], 87);
    assert_eq!(s["funds"]["multiple"], 30);
    assert_eq!(s["funds"], audited["funds"]);
    assert!(!regular.join("fund_days.json").exists());
    let receipts: Value =
        serde_json::from_slice(&fs::read(checked.join("fund_days.json")).unwrap()).unwrap();
    for a in s["funds"]["accounts"].as_array().unwrap() {
        let name = a["group"].as_str().unwrap();
        assert_eq!(a["initial_cash"], 18_000_000);
        assert_eq!(
            a["opening_shares"],
            serde_json::json!([3000, 3000, 3000, 3000, 3000])
        );
        assert_eq!(a["dividends"], 0);
        assert_eq!(a["rights_open"], 0);
        assert_eq!(a["rights_close"], 0);
        assert_eq!(a["eligible_ticks"], serde_json::json!([0, 0, 0, 0, 0]));
        assert_eq!(a["statement"]["deposited"], 0);
        assert_eq!(a["statement"]["withdrawn"], 0);
        assert!(a.get("policy").is_none() && a.get("outside").is_none());
        assert_eq!(s["groups"][name]["rejects"], 0);
        assert!(a["trades"].as_i64().unwrap() > 0);
        assert_eq!(receipts[name].as_array().unwrap().len(), 65);
    }
    assert!(!regular.join("classic_orders.json").exists());
    assert_eq!(audited["classic_audit"], true);
    for file in [
        "accounts.jsonl",
        "bars.json",
        "roster.json",
        "sessions.json",
        "rights.json",
    ] {
        assert!(
            fs::read(regular.join(file)).unwrap() == fs::read(checked.join(file)).unwrap(),
            "{file}"
        );
    }
    let orders: Vec<Value> =
        serde_json::from_slice(&fs::read(checked.join("classic_orders.json")).unwrap()).unwrap();
    assert!(orders.iter().all(|r| r["tick"].as_u64().unwrap() >= 2000));
    for name in ["turtle", "sma", "bollinger", "pairs"] {
        assert!(
            orders
                .iter()
                .any(|r| r["group"] == name && r["filled"].as_i64().unwrap() > 0),
            "{name}"
        );
    }
    fs::remove_dir_all(tmp).unwrap();
}

#[test]
fn open_world_keeps_private_income_and_accounts_for_cash_and_stock_separately() {
    let nonce = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let tmp = std::env::temp_dir().join(format!("open-five-{}-{nonce}", std::process::id()));
    fs::create_dir(&tmp).unwrap();
    let mut flags = vec![
        "--five-world",
        // Let the 40-desk market finish waiting and reach real replacements.
        "--ticks",
        "14400",
        "--entry-stock-pct",
        "100",
        "--hold-pct",
        "50",
        "--fund-size",
        "5",
        "--fund-rotation",
        "1",
    ];
    let regular = tmp.join("regular");
    let checked = tmp.join("checked");
    let s = run(&regular, &flags);
    flags.push("--audit");
    let audited = run(&checked, &flags);
    for style in ["turtle", "sma", "bollinger", "pairs"] {
        assert!(s["groups"][style]["count"].as_u64().unwrap() > 0, "{style}");
    }
    let f = &s["funds"];
    assert_eq!(f["accounts"][0]["group"], "fund_north");
    assert_eq!(f["accounts"][1]["group"], "fund_south");
    assert_eq!(f["accounts"][2]["group"], "fund_tide");
    assert_eq!(f["accounts"][0]["initial_cash"], 3_000_000);
    assert_eq!(f["exit_open_ticks"], 3 * 1080);
    for r in f["standings"].as_array().unwrap() {
        let a = f["accounts"]
            .as_array()
            .unwrap()
            .iter()
            .find(|a| a["group"] == r["group"])
            .unwrap();
        assert_eq!(r["complete"], a["residual_abs_shares"] == 0);
        if r["complete"] == true {
            assert_eq!(r["score"], a["cash_change"]);
        } else {
            assert!(r.get("rank").is_none() && r["score"].is_null());
        }
    }
    assert_eq!(s["scale"], 10000);
    assert_eq!(s["settings"]["five"]["capital"]["withdraw_pct"], 0);
    assert!(s.get("client_funds").is_none() && !regular.join("reinvestment.json").exists());
    assert!(s["roster"]["waits"]["started"].as_u64().unwrap() > 0);
    assert_eq!(s["stocks"][4]["closing_center"], 250.0);
    assert_eq!(s["outside"], audited["outside"]);
    for file in [
        "accounts.jsonl",
        "roster.json",
        "bars.json",
        "regimes.json",
        "rights.json",
    ] {
        assert!(
            fs::read(regular.join(file)).unwrap() == fs::read(checked.join(file)).unwrap(),
            "{file}"
        );
    }
    let ext = &s["outside"];
    let n = s["roster"]["entries"].as_i64().unwrap();
    assert!(n > 0);
    assert_eq!(ext["stock_entries"], n);
    assert_eq!(
        ext["admissions"].as_i64().unwrap() + ext["issue_cost"].as_i64().unwrap(),
        n * 300_000
    );
    let mut cash = 0;
    let mut float = [0i64; 5];
    for line in fs::read_to_string(regular.join("accounts.jsonl"))
        .unwrap()
        .lines()
    {
        let row: Value = serde_json::from_str(line).unwrap();
        cash += row["cash_change"].as_i64().unwrap();
        let f = &row["statement"];
        assert_eq!(
            row["adjusted"],
            row["marked"].as_i64().unwrap() - f["deposited"].as_i64().unwrap()
                + f["withdrawn"].as_i64().unwrap()
                - row["outside"]["issue_cost"].as_i64().unwrap_or(0)
        );
        for (i, q) in float.iter_mut().enumerate() {
            *q += row["closing_shares"][i].as_i64().unwrap();
        }
    }
    for (i, q) in float.iter().enumerate() {
        let st = &s["stocks"][i];
        assert_eq!(*q, st["closing_shares"].as_i64().unwrap());
        assert_eq!(
            *q,
            st["initial_shares"].as_i64().unwrap() + ext["issued"][i].as_i64().unwrap()
        );
    }
    assert_eq!(cash, -s["treasury"].as_i64().unwrap());
    fs::remove_dir_all(tmp).unwrap();
}
