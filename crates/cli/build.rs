//! Record build-time provenance even if the executable is later copied.
use std::process::Command;

fn git(args: &[&str]) -> Option<String> {
    let out = Command::new("git")
        .arg("-C")
        .arg("../..")
        .args(args)
        .output()
        .ok()?;
    out.status
        .success()
        .then(|| String::from_utf8_lossy(&out.stdout).trim().to_owned())
}

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=../../Cargo.lock");
    println!("cargo:rerun-if-changed=../../Cargo.toml");
    for name in ["cli", "bot-api", "bots", "market"] {
        println!("cargo:rerun-if-changed=../{name}/Cargo.toml");
        println!("cargo:rerun-if-changed=../{name}/src");
    }
    let Some(revision) = git(&["rev-parse", "--verify", "HEAD"]) else {
        println!("cargo:rustc-env=MARKET_VERSION=source-archive");
        return;
    };
    // Worktrees can have separate Git directories.
    for name in [
        "HEAD".into(),
        "packed-refs".into(),
        git(&["symbolic-ref", "-q", "HEAD"]).unwrap_or_default(),
    ] {
        if !name.is_empty() {
            if let Some(path) = git(&["rev-parse", "--path-format=absolute", "--git-path", &name]) {
                if std::path::Path::new(&path).exists() {
                    println!("cargo:rerun-if-changed={path}");
                }
            }
        }
    }
    let dirty = git(&[
        "status",
        "--porcelain",
        "--",
        "Cargo.toml",
        "Cargo.lock",
        "crates/cli",
        "crates/bot-api",
        "crates/bots",
        "crates/market",
    ]);
    let suffix = match dirty.as_deref() {
        Some("") => "",
        Some(_) => "-dirty",
        None => "-unknown",
    };
    println!("cargo:rustc-env=MARKET_VERSION={revision}{suffix}");
}
