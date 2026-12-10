const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function loadInterface() {
  const nodes = new Map();
  const requests = [];
  const node = (id) => {
    if (!nodes.has(id)) nodes.set(id, {
      value: '', checked: false, disabled: false, dataset: {}, style: {},
      classList: { toggle() {}, add() {}, remove() {}, contains() { return false; } },
      querySelectorAll() { return []; },
    });
    return nodes.get(id);
  };
  const context = vm.createContext({
    document: { getElementById: node, querySelectorAll() { return []; } },
    localStorage: { getItem() { return null; }, setItem() {} },
    window: { addEventListener() {} },
    alert(message) { throw new Error(message); },
    setTimeout() {}, clearTimeout() {}, setInterval() {}, clearInterval() {},
    fetch(url, options) {
      requests.push({ url, options });
      // Startup and polling remain pending; submitting a render resolves normally.
      if (url === '/api/render') return Promise.resolve({
        ok: true, json: async () => ({ job_id: 'test-render' }),
      });
      return new Promise(() => {});
    },
  });
  const web = path.join(__dirname, '..', 'web');
  vm.runInContext(fs.readFileSync(path.join(web, 'app.js'), 'utf8'), context);
  const montageRender = context.startRender;
  vm.runInContext(fs.readFileSync(path.join(web, 'lab.js'), 'utf8'), context);
  node('music').value = 'local-test-song.wav';
  node('duration').value = '10';
  node('fps').value = '30';
  node('resolution').value = '720p';
  node('min_kills').value = '1';
  return { context, montageRender, node, requests };
}

test('Effect Lab does not replace montage helpers in the global scope', () => {
  const ui = loadInterface();
  assert.equal(ui.context.startRender, ui.montageRender);
  assert.equal(typeof ui.context.window.labOpen, 'function');
  assert.equal(ui.context.L, undefined);
  assert.equal(ui.context.request, undefined);
});

for (const [button, mode] of [['finalBtn', 'final'], ['previewBtn', 'preview']]) {
  test(`${button} submits a ${mode} montage with Effect Lab loaded`, async () => {
    const ui = loadInterface();
    assert.equal(ui.node('labShot').value, '');
    await ui.node(button).onclick();
    const renders = ui.requests.filter((r) => r.url === '/api/render');
    assert.equal(renders.length, 1);
    const body = JSON.parse(renders[0].options.body);
    assert.equal(body.mode, mode);
    assert.equal(body.music_path, 'local-test-song.wav');
    assert.equal(ui.node('finalBtn').disabled, true);
    assert.equal(ui.node('previewBtn').disabled, true);
    assert.equal(ui.requests.some((r) => r.url === '/api/lab/render'), false);
  });
}
