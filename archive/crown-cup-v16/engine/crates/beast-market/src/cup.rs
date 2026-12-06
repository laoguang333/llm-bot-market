use crate::{championship::Entry, cup_api::*, exchange::Exchange, model::*, use_value::Prices};
use bot_api::Side;
use crate::cup_api::Order;
pub const NAMES: [&str;4] = ["Sol","Terra","Luna","Codex"];
pub fn team(id: usize, cfg: &Config) -> Option<usize> {
    let old = cfg.players - cfg.cup_team_size * 4;
    (cfg.cup_team_size > 0 && id >= old && id < cfg.players).then(|| (id-old)/cfg.cup_team_size)
}
pub fn decide(team: usize, view: &View, mem: &mut Memory) -> Decision {
    [crate::sol::decide,crate::terra::decide,crate::luna::decide,crate::codex::decide][team](view,mem)
}
pub fn retreat(team: usize, view: &Round) -> bool {
    [crate::sol::retreat,crate::terra::retreat,crate::luna::retreat,crate::codex::retreat][team](view)
}
pub fn observe(id:usize, tick:u32, cfg:&Config, ex:&Exchange, prices:&Prices) -> (View, Vec<Entry>) {
    let a=&ex.accounts[id];
    let recipe=cfg.recipe();
    let rules=cfg.championship.unwrap();
    let books=std::array::from_fn(|k|{
        let base=recipe.base(KINDS[k]); let asset=Asset::Gear(base);
        let own=|side|a.orders.get(&(asset,side)).map_or((0,0),|o|(o.price,o.qty));
        let top=|side|ex.books.get(&asset).and_then(|b| b.price_levels(side).next()).map_or((0,0),|(p,n,_)|(p,n));
        let (bid,bid_qty)=top(Side::Buy); let (ask,ask_qty)=top(Side::Sell);
        Book {can_equip:a.can_equip(KINDS[k]),ready:a.ready_gear(base),free:a.qty(asset),bid,ask,bid_qty,ask_qty,my_bid:own(Side::Buy),my_ask:own(Side::Sell),mark:prices.mark(asset)}
    });
    let mut entries=Vec::new(); let mut pieces=Vec::new();
    let mut add=|gear, bound, expires, qty|{
        let entry=Entry{gear,permanent:bound,stake:0};
        let odds=std::array::from_fn(|i| prices.opening_forecast(Entry{stake:WAGERS[i],..entry}));
        let mut piece=Piece{kind:5,level:0,durability:0,qty,bound,expires,upgrade_copies:0,upgrade_fee:0,bind_fee:0,can_upgrade:false,can_bind:false,odds};
        if let Loadout::Equipped(g)=gear {
            piece.kind=g.kind as usize; piece.level=g.level; piece.durability=g.durability;
            piece.upgrade_copies=recipe.copies(g);piece.upgrade_fee=cfg.upgrade_charge(g);piece.bind_fee=rules.bind_fee(g);
            piece.can_upgrade=!bound && a.can_feed_copies(g,recipe) && piece.upgrade_fee<=a.cash;
            piece.can_bind=!bound && a.may_bind && piece.bind_fee<=a.cash && !a.permanent.keys().any(|b|b.kind==g.kind&&b.level==g.level);
        }
        entries.push(entry); pieces.push(piece);
    };
    add(Loadout::Unarmed,false,0,1);
    for (&g,rec) in &a.permanent {
        if a.can_equip(g.kind) && rec.lasts_through(tick+cfg.lock_ticks){add(Loadout::Equipped(g),true,rec.expires_at.unwrap_or(u32::MAX),1);}
    }
    for &asset in a.bag.keys(){
        if let Asset::Gear(g)=asset {
            let n=a.ready_gear(g);
            if n>0 && a.can_equip(g.kind){add(Loadout::Equipped(g),false,0,n);}
        }
    }
    (View{tick,ticks:cfg.ticks,wind:rules.wind(tick) as usize,cash:a.cash, starts:a.stats.starts,crowns:a.stats.crowns,mean_stake:ex.mean_stake,books,pieces},entries)
}
pub fn place(ex:&mut Exchange,id:usize,tick:u32,order:Order) {
    let (k,side,price,qty)=match order {
        Order::None=>return,
        Order::CancelBid(k)|Order::CancelAsk(k) if k<N=>{
            let side=if matches!(order,Order::CancelBid(_)){Side::Buy}else{Side::Sell};
            ex.cancel_side(id,Asset::Gear(ex.recipe.base(KINDS[k])),side,tick);return
        }
        Order::Buy(k,p,n,b) if k<N && p>0 && n>0 && b>0=>{
            ex.buy_now(id,tick,ex.recipe.base(KINDS[k]),p,n,b);return
        }
        Order::Bid(k,p,n)=>(k,Side::Buy,p,n),Order::Ask(k,p,n)=>(k,Side::Sell,p,n),_=>return,
    };
    if k<N && price>0 && qty>0 {
        ex.quote(id,tick,Asset::Gear(ex.recipe.base(KINDS[k])),side,price,qty);
    }
}
