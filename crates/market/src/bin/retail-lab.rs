//! Local futures simulator. See docs/trading-world-engine.md.
mod retail;

use anyhow::{bail, Result};
use retail::world;
use std::path::Path;

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    match args.as_slice() {
        [_, cmd, root, code, book] if cmd == "behavior" => {
            world::player::experiment::run(Path::new(root), code, Path::new(book))
        }
        [_, cmd, root, code, book] if cmd == "player" => {
            world::player::run(Path::new(root), code, Path::new(book))
        }
        [_, cmd, root, code, book] if cmd == "plans" => {
            world::run(Path::new(root), code, true, Some(Path::new(book)))
        }
        [_, cmd, root, code] if matches!(cmd.as_str(), "plans" | "horizons") => {
            world::run(Path::new(root), code, cmd == "plans", None)
        }
        [_, cmd, ..] if cmd == "behavior" => {
            bail!("usage: retail-lab behavior MODEL_DIR PRODUCT CASE_DIR")
        }
        [_, cmd, ..] if cmd == "player" => {
            bail!("usage: retail-lab player MODEL_DIR PRODUCT CASE_DIR")
        }
        [_, cmd, ..] if cmd == "plans" => {
            bail!("usage: retail-lab plans MODEL_DIR PRODUCT [CASE_DIR]")
        }
        [_, cmd, ..] if cmd == "horizons" => bail!("usage: retail-lab horizons MODEL_DIR PRODUCT"),
        _ => retail::legacy::run(&args),
    }
}
