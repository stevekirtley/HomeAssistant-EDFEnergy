const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');

process.env.TZ = 'Europe/London';
const script = process.env.EDF_PANEL || path.resolve(__dirname,
  '../../custom_components/edfenergy_uk/www/edf-energy-panel.js');

function dashboard(tab, time = '2026-12-26T13:00Z') {
  let Panel;
  class Clock extends Date {
    static now() { return Date.parse(time); }
    constructor(...args) { super(...(args.length ? args : [Clock.now()])); }
  }
  vm.runInNewContext(fs.readFileSync(script, 'utf8'), {
    Date: Clock,
    HTMLElement: class { attachShadow() { this.shadowRoot = {children: [{}]}; } },
    customElements: {
      get: name => name === 'edf-energy-consumption-card',
      define: (name, cls) => { if (name === 'edf-energy-panel') Panel = cls; },
    },
  });
  const panel = new Panel();
  panel._activeTab = tab;
  panel._selectedDateKey = '2026-12-25';
  panel._showAccountTab = () => true;
  panel._beta = {};
  panel._accountLoading = panel._flexLoading = panel._feeLoading = true;
  for (const name of ['_attachListeners', '_loadForTab', '_loadNotices', '_loadSupportLinks'])
    panel[name] = () => {};
  return (windows, at = time) => {
    time = at;
    panel.hass = {states: { 'event.edf_energy_test_free_electricity_session_events':
      { attributes: {free_electricity_windows: windows} } }};
    return panel.shadowRoot.innerHTML.split('<div class="content">').pop();
  };
}

const slot = (start, end, source = 'power_perks') => ({
  code: start, start: '2026-12-' + start + ':00Z', end: '2026-12-' + end + ':00Z', source,
});
const first = slot('26T23', '27T00');
const second = slot('27T00', '27T06');
const later = slot('27T22', '27T23');
const past = slot('25T08', '25T16');

for (const tab of ['overview', 'perks']) {
  test(tab + ' lists all upcoming periods regardless of the history date', () => {
    const render = dashboard(tab);
    const windows = [later, second, past, first, slot('27T06', '27T08', 'sunday_saver')];
    const html = render(windows);
    assert.match(html, /23:00.*06:00.*\s+.*\(7h\)[\s\S]*22:00.*23:00.*\s+.*\(1h\)/);
    assert.equal(html.match(/>Planned</g).length, 2);
    assert.equal(html.includes('(8h)'), tab === 'overview');
    assert.equal(first.end, '2026-12-27T00:00Z');
    assert.match(render(windows, '2026-12-27T01:00Z'), /\(7h\)[\s\S]*>Active</);
    assert.doesNotMatch(render(windows, '2026-12-27T06:00Z'), /\(7h\)/);
  });
}

test('perks responds to revised end times and preserves source labels and gaps', () => {
  const render = dashboard('perks');
  const extra = slot('27T05', '27T07', 'flextras_hours');
  assert.match(render([first, first, second, extra]), /\(8h\)[\s\S]*Power Perks \+ Flextras free hours/);
  const updated = render([first, first, slot('27T00', '27T04'), extra]);
  assert.match(updated, /\(5h\)[\s\S]*\(2h\)/);
  assert.doesNotMatch(render([past]), /Upcoming Free Electricity/);
});

test('clock change uses elapsed hours and equivalent offset boundaries', () => {
  const render = dashboard('perks', '2026-10-24T12:00Z');
  assert.match(render([
    {start: '2026-10-25T00:00:00+01:00', end: '2026-10-25T01:00:00+01:00'},
    {start: '2026-10-25T00:00:00Z', end: '2026-10-25T06:00:00Z'},
  ]), /\(7h\)/);
});
