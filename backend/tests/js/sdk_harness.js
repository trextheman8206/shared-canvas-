const { readFileSync } = require('fs');
const { runInNewContext } = require('vm');
const assert = require('node:assert/strict');
const sent = [];
const handlers = {};
const parent = { postMessage: (msg) => sent.push(msg) };
const window = { parent, addEventListener: (name, fn) => handlers[name] = fn };
const keys = {};
const document = { addEventListener: (name, fn) => keys[name] = fn };
class UIEvent { constructor() { this.isTrusted = true; } }
runInNewContext(readFileSync(process.argv[2], 'utf8'), { window, document, UIEvent, navigator: { userAgent: 'Android SharedCanvasAndroid/8' } });
const { CW } = window;
const receive = (name, callId) => handlers.message({ source: parent, data: { __cw: 1, type: 'action', name, callId } });
const turn = () => new Promise(setImmediate);
async function run() {
  let finish;
  CW.onAction('slow', async () => { await new Promise(r => finish = r); CW.set('a', 1); });
  CW.onAction('fast', () => CW.set('b', 2));
  receive('slow', 'first'); receive('fast', 'second');
  await turn();
  window.event = new UIEvent(); CW.set('human', 3); delete window.event;
  assert.equal(sent[0].source, 'human');
  assert.equal(sent[0].callId, null);
  finish(); await turn();
  assert.deepEqual(sent.filter(x => x.source === 'action').map(x => [Object.keys(x.patch)[0], x.callId]), [['a','first'],['b','second']]);
  assert.deepEqual(sent.filter(x => x.type === 'action_result').map(x => x.callId), ['first','second']);
  CW.download(new Blob(['a file'], {type:'text/plain'}), 'test.txt');
  assert.equal(sent.at(-1).type, 'download');
  assert.equal(sent.at(-1).name, 'test.txt');
  assert.equal(await sent.at(-1).blob.text(), 'a file');

  const undo = {}, redo = {};
  const remember = CW.editHistory(() => {}, { undo, redo });
  assert.equal(undo.disabled, true);
  remember(() => { CW.set('note', 'blank'); CW.set('arrow', 'link'); });
  assert.equal(undo.disabled, false);
  const press = (key, typing = false) => keys.keydown({
    key, ctrlKey: true, target: { closest: () => typing }, preventDefault() {},
  });
  press('z', true);
  assert.equal(CW.state.note, 'blank');
  press('z');
  assert.equal(CW.state.note, undefined);
  assert.equal(CW.state.arrow, undefined);
  assert.equal(sent.at(-1).expected.note, 'blank');
  assert.equal(sent.at(-1).expected.arrow, 'link');
  assert.equal(redo.disabled, false);
  press('y');
  assert.equal(CW.state.note, 'blank');
  handlers.message({ source: parent, data: { __cw: 1, type: 'apply', patch: { note: 'other device' } } });
  const count = sent.length;
  press('z');
  assert.equal(sent.length, count);
  assert.equal(CW.state.note, 'other device');
  assert.equal(CW.state.arrow, 'link');
}
run().catch(e => { console.error(e); process.exitCode = 1; });
