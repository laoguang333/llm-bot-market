// Smoke-test the generated standalone report with no browser dependencies.
// node script/tests/test_dividend_wave.js docs/dividend/research/wave/index.html
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');

class Select {
    constructor() {
        this.options = [];
        this.selectedIndex = -1;
    }
    replaceChildren(...nodes) {
        this.options = nodes;
        this.selectedIndex = nodes.length ? 0 : -1;
        this.innerHTML = this.textContent = '';
    }
    get value() {
        return this.options[this.selectedIndex]?.value || '';
    }
    set value(v) {
        this.selectedIndex = this.options.findIndex(x => x.value === String(v));
    }
}

const html = readFileSync(process.argv[2], 'utf8');
const ids = Object.fromEntries([...html.matchAll(/ id="(\w+)"/g)].map(m => [m[1], new Select()]));
const ctx = vm.createContext({
    document: {getElementById: id => ids[id]},
    Option: class { constructor(t,v) { this.text = t; this.value = String(v); } }
});
ids.filter.replaceChildren(...['all','any','ok','fail','keep','lost'].map(value=>({value})));
ids.side.replaceChildren({value:'1'}, {value:'-1'});
vm.runInContext(html.match(/<script>([\s\S]+)<\/script>/)[1],ctx);
let views = 0;
for (const p of ids.pop.options) for (const side of ids.side.options) {
    ids.pop.value = p.value;
    ids.side.value = side.value;
    ids.side.onchange();
    for (const mode of ids.mode.options) {
        ids.mode.value = mode.value;
        ids.mode.onchange();
        for (const kind of ids.kind.options) {
            ids.kind.value = kind.value;
            ids.kind.onchange();
            for (const f of ids.filter.options) {
                ids.filter.value = f.value;
                ids.filter.onchange();
                if (!ids.which.options.length) {
                    assert(!['all','any'].includes(f.value));
                    assert(ids.prev.disabled && ids.next.disabled);
                    continue;
                }
                if (!ids.next.disabled) {
                    ids.next.onclick();
                    assert(!ids.prev.disabled);
                    ids.prev.onclick();
                }
                assert.equal(ids.which.selectedIndex,0);
                assert.match(ids.chart.innerHTML, /polyline/);
                assert.doesNotMatch(ids.chart.innerHTML+ids.stats.innerHTML+ids.ledger.textContent,/NaN|undefined|Infinity/);
                views++;
            }
        }
    }
}
console.log('Verified chart states:',views);
