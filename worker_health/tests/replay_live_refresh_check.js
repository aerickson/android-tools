/* Exercise both HTTP updates and file:// reloads with a minimal browser model. */
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const script = fs.readFileSync(0, 'utf8').replace(/^<script>\s*/, '').replace(/\s*<\/script>$/, '');

function environment(protocol, saved = new Map()) {
    let details = [
        {id: 'workload', tagName: 'DETAILS', open: true},
        {id: 'binary', tagName: 'DETAILS', open: true},
    ];
    let scroller = {scrollLeft: 37};
    const button = {hidden: true};
    const status = {textContent: ''};
    const events = {};
    const env = {reloaded: false, scrolled: null, saved};
    const document = {
        querySelectorAll(selector) {
            if (selector === 'details[id][open]') return details.filter(item => item.open);
            if (selector === '.table, .attempt-table') return [scroller];
            throw Error(selector);
        },
        getElementById(id) {
            if (id === 'refresh-status') return status;
            if (id === 'refresh-button') return button;
            if (id === 'report-content') return {replaceWith() {
                details = details.map(item => ({...item, open: false}));
                scroller = {scrollLeft: 0};
            }};
            return details.find(item => item.id === id) || null;
        },
        addEventListener(event, fn) { events[event] = fn; },
    };
    const location = {protocol, pathname: '/report.html', href: protocol + '//localhost/report.html', reload() { env.reloaded = true; }};
    const context = {
        document, location, window: {scrollX: 12, scrollY: 345, scrollTo(x, y) { env.scrolled = [x, y]; }},
        sessionStorage: {getItem: key => saved.get(key) || null, setItem: (key, value) => saved.set(key, value), removeItem: key => saved.delete(key)},
        requestAnimationFrame: fn => fn(),
        setInterval(fn, ms) { assert.equal(ms, 30000); env.tick = fn; },
        DOMParser: class { parseFromString() { return {getElementById: () => ({})}; } },
        fetch: protocol === 'file:' ? async () => { throw Error('file access blocked'); }
            : async () => ({ok: true, text: async () => '<main></main>'}),
        Date, JSON, Array,
    };
    vm.runInNewContext(script, context);
    Object.assign(env, {details: () => details, scroller: () => scroller, button, status, events});
    return env;
}

(async () => {
    const http = environment('http:');
    assert.equal(http.button.hidden, false);
    await http.tick();
    assert.ok(http.details().every(item => item.open));
    assert.equal(http.scroller().scrollLeft, 37);
    assert.deepEqual(http.scrolled, [12, 345]);
    assert.match(http.status.textContent, /^Refreshed /);

    const file = environment('file:');
    await file.tick();
    assert.equal(file.reloaded, true);
    assert.equal(file.saved.size, 1);
    const restored = environment('file:', file.saved);
    assert.ok(restored.details().every(item => item.open));
    assert.deepEqual(restored.scrolled, [12, 345]);
    assert.equal(restored.saved.size, 0);
})().catch(error => { console.error(error); process.exitCode = 1; });
