// A stand-in for Quiet Post's native messaging helper (com.quietpost.signin), for the e2e test.
// Chromium starts it; it answers each request from the JSON file named by QP_FAKE_STATE:
//   { "addresses": ["…"], "messages": [ { id, from, to, subject, receivedAt, codes, links } ] }
import fs from 'node:fs';

const state = () => {
  try {
    return JSON.parse(fs.readFileSync(process.env.QP_FAKE_STATE ?? '', 'utf8'));
  } catch {
    return { addresses: [], messages: [] };
  }
};

// Count starts: the panel should keep one connection open rather than start a helper per request.
if (process.env.QP_FAKE_STATE) fs.appendFileSync(`${process.env.QP_FAKE_STATE}.starts`, 'x');

function send(obj) {
  const body = Buffer.from(JSON.stringify(obj), 'utf8');
  const head = Buffer.alloc(4);
  head.writeUInt32LE(body.length, 0);
  process.stdout.write(Buffer.concat([head, body]));
}

let buf = Buffer.alloc(0);
process.stdin.on('data', (chunk) => {
  buf = Buffer.concat([buf, chunk]);
  while (buf.length >= 4) {
    const len = buf.readUInt32LE(0);
    if (buf.length < 4 + len) return;
    const msg = JSON.parse(buf.subarray(4, 4 + len).toString('utf8'));
    buf = buf.subarray(4 + len);
    const s = state();
    if (msg.type === 'ping') send({ ok: true, app: 'Quiet Post', version: 'test', addresses: s.addresses ?? [] });
    else if (msg.type === 'signin-messages') send({ ok: true, messages: (s.messages ?? []).filter((m) => m.receivedAt >= (msg.since ?? 0)).slice(0, msg.limit ?? 10) });
    else send({ ok: false, error: 'unknown request' });
  }
});
process.stdin.on('end', () => process.exit(0));
