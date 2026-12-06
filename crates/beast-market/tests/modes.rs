use serde_json::Value;
use std::{fs, process::Command};

#[test]
fn normal_and_audit_modes_have_the_same_accounts_crowns_and_settlement() {
    let root = std::env::temp_dir().join(format!(
        "beast-modes-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    fs::create_dir(&root).unwrap();
    let scenario = root.join("short.toml");
    // Exercise multiple tape compactions, wind changes and binding expiries.
    let config = include_str!("../scenarios/v16.toml")
        .replace("players = 4000", "players = 160")
        .replace("ticks = 4800", "ticks = 180")
        .replace(
            "valuation_history_ticks = 600",
            "valuation_history_ticks = 40",
        );
    fs::write(&scenario, config).unwrap();
    let run = |audit| {
        let dir = root.join(if audit { "audit" } else { "normal" });
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_beast-market"));
        cmd.arg(&scenario)
            .arg("--out")
            .arg(&dir)
            .env("BEAST_THREADS", "1");
        if audit {
            cmd.arg("--audit");
        }
        assert!(cmd.status().unwrap().success());
        let summary: Value =
            serde_json::from_slice(&fs::read(dir.join("summary.json")).unwrap()).unwrap();
        let accounts = fs::read_to_string(dir.join("accounts.csv")).unwrap();
        if audit {
            for name in [
                "events.jsonl",
                "trades.csv",
                "books.csv",
                "holdings.csv",
                "valuations.csv",
                "routes.csv",
                "bound-equipment.csv",
                "dealers.csv",
            ] {
                assert!(dir.join(name).is_file(), "{name}");
            }
        } else {
            assert_eq!(fs::read_dir(dir).unwrap().count(), 2);
        }
        (summary, accounts)
    };
    let (normal, accounts) = run(false);
    let (mut audit, checked) = run(true);
    assert_eq!(normal["ledger"]["audits"], 1);
    assert_eq!(audit["ledger"]["audits"], 182);
    audit["ledger"]["audits"] = Value::from(1);
    assert_eq!(normal, audit);
    assert_eq!(accounts, checked);
    let col = accounts
        .lines()
        .next()
        .unwrap()
        .split(',')
        .position(|c| c == "bound_crowns")
        .unwrap();
    let crowns: u64 = accounts
        .lines()
        .skip(1)
        .map(|line| line.split(',').nth(col).unwrap().parse::<u64>().unwrap())
        .sum();
    assert!(crowns > 0);
    assert_eq!(normal["ledger"]["tables"], crowns);
    fs::remove_dir_all(root).unwrap();
}
