//! Anonymous observations and legal actions for a single independent entrant.
#![allow(dead_code)]
pub const N: usize = 5;
pub const WAGERS: [i64;8] = [0,20_000,50_000,100_000,200_000,400_000,800_000,1_600_000];
pub type Memory = [f64;32];
#[derive(Clone, Copy)]
pub struct Book {
    pub can_equip: bool,
    pub ready: i64, // free, usable base pieces
    pub free: i64, // includes purchases still cooling
    pub bid: i64, pub ask: i64, // best quotes in cents, zero if missing
    pub bid_qty: i64, pub ask_qty: i64, // displayed quantity at top
    pub my_bid: (i64,i64), pub my_ask: (i64,i64), // price, quantity
    pub mark: i64, // public market estimate in cents
}
#[derive(Clone, Copy)]
pub struct Piece {
    pub kind: usize, // 0 mouse, 1 leopard, 2 tiger, 3 lion, 4 elephant, 5 unarmed
    pub level: u32, pub durability: u32, pub qty: i64,
    pub bound: bool, pub expires: u32, // bound candidates last through this table
    pub upgrade_copies: i64, pub upgrade_fee: i64, pub bind_fee: i64,
    pub can_upgrade: bool, pub can_bind: bool,
    pub odds: [f64;8], // public raw win estimate versus recent field at each wager
}
pub struct View {
    pub tick: u32, pub ticks: u32, pub wind: usize, pub cash: i64,
    pub starts: u32, pub crowns: u32, pub mean_stake: i64,
    pub books: [Book;N], pub pieces: Vec<Piece>, // first candidate is unarmed
}
#[derive(Clone, Copy)]
pub enum Order {
    None,
    Bid(usize,i64,i64), Ask(usize,i64,i64), // kind, limit price, total order qty
    Buy(usize,i64,i64,i64), // IOC kind, limit price, qty, all-in cash budget
    CancelBid(usize), CancelAsk(usize),
}
#[derive(Clone, Copy)]
pub enum Act {
    Rest, Enter(usize,usize), // piece index, wager index; capped at affordable tier
    Upgrade(usize), Bind(usize), // ordinary piece index
}
pub struct Decision {pub order: Order, pub action: Act}
pub struct Round {
    pub round: u32, pub cash: i64, pub tick: u32, pub ticks: u32,
    pub stake: i64, pub pot: i64, pub win_vs: Vec<f64>, // anonymous live rivals
    pub rival_stakes: Vec<i64>, // same order as win_vs, sorted by public strength
}
