// Run inside the evaluation runner container, before logging in.
import assert from 'node:assert/strict';
import dns from 'node:dns/promises';
import net from 'node:net';

function connect(host, port, onConnect) {
  return new Promise((resolve, reject) => {
    const socket = net.createConnection({host, port});
    socket.setTimeout(4_000);
    socket.once('timeout', () => socket.destroy(new Error(`Unexpected timeout connecting to ${host}`)));
    socket.once('error', reject);
    socket.once('connect', () => onConnect(socket, resolve));
  });
}

await assert.rejects(connect('192.0.2.1', 443, (socket, resolve) => {
  socket.destroy();
  resolve();
}), {code: 'ENETUNREACH'});
await assert.rejects(dns.lookup('example.com'), {code: /^(?:EAI_AGAIN|ENOTFOUND)$/});
await connect('egress', 8080, (socket, resolve) => {
  socket.write('CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n');
  let response = '';
  socket.on('data', (data) => {
    response += data;
    if (response.includes('\r\n')) {
      socket.destroy();
      resolve(response.split('\r\n')[0]);
    }
  });
  socket.once('end', () => resolve(response));
}).then((status) => assert.match(status, /^HTTP\/1\.[01] 403\b/));

for (const [target, expected] of [
  ['https://auth.openai.com/.well-known/openid-configuration', 200],
  ['https://api.openai.com/v1/models', 401],
]) {
  const response = await fetch(target, {signal: AbortSignal.timeout(8_000), redirect: 'manual'});
  assert.equal(response.status, expected, target);
  await response.body?.cancel();
}
console.log('PASS unauthenticated egress: no direct route/public DNS; unlisted CONNECT denied; approved hosts reachable');
