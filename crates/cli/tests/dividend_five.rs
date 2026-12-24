//! Exercise the actual CLI, including the observer chain and compact tape.
use serde_json::Value;
use std::{fs, path::Path, process::Command, time::SystemTime};

fn run(out: &Path, flags: &[&str]) -> Value {
    let result = Command::new(env!("CARGO_BIN_EXE_dividend-lab"))
        .current_dir(Path::new(env!("CARGO_MANIFEST_DIR")).join("../.."))
        .args([
            "--five",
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
    assert_eq!(first["stocks"].as_array().unwrap().len(), 5);
    assert_eq!(first["earners"], 20);
    assert_eq!(first["accounts"], 44);
    assert_eq!(first["roster"]["floor"], 32);
    assert!((32..40).contains(&first["roster"]["min_trading"].as_u64().unwrap()));
    assert!(first["roster"]["exits"].as_u64().unwrap() > 0);
    assert!(!simple.join("balances.json").exists());
    assert!(!simple.join("unwind.json").exists());
    let other = run(&audit, &["--audit", "--full-tape"]);
    assert_eq!(other["balances_every"], 50);
    assert_eq!(other["unwind_audit"], true);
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
    assert_eq!(a["opening"], b["opening"]);
    assert_eq!(a["points"].as_array().unwrap().len(), 700);
    assert!(a["points"].as_array().unwrap()[..400] == b["points"].as_array().unwrap()[..400]);
    assert_ne!(a["points"][699]["prefix"], b["points"][699]["prefix"]);
    fs::remove_dir_all(tmp).unwrap();
}
