import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { createServer } from 'node:http';
import { pathToFileURL } from 'node:url';

const MAX_BODY_BYTES = 32 * 1024;
const RULES = {
  concurrent: { name: 'Remote concurrent streams', events: ['violation_detected'] },
  downgrade: {
    name: 'Remote 4K downgrade',
    events: ['stream_started', 'violation_detected'],
  },
};

function loadConfig(path) {
  const config = JSON.parse(readFileSync(path, 'utf8'));
  const ids = Object.keys(RULES).map((name) => config.rules?.[name]);
  if (
    typeof config.channel !== 'string' ||
    !/^[1-9][0-9]{14,21}$/.test(config.channel) ||
    new Set(ids).size !== ids.length ||
    ids.some((value) => !/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value))
  ) {
    throw new Error('Relay requires a Discord channel and two Tracearr automation IDs');
  }
  return config;
}

export function formatNotification(config, packet) {
  const kind = Object.keys(RULES).find((name) => config.rules[name] === packet?.automation?.id);
  const rule = RULES[kind];
  if (!rule?.events.includes(packet.event) || packet.automation.name !== rule.name) return null;

  const rawTime = packet.timestamp;
  if (typeof rawTime !== 'string' || rawTime.length > 40) return null;
  const date = new Date(rawTime);
  if (!Number.isFinite(date.getTime())) return null;

  const timestamp = date.toISOString();
  const isTest = packet.automation.title === 'Delivery test';
  const event = createHash('sha256')
    .update(`${kind}|${packet.event}|${timestamp}|${isTest}`)
    .digest('hex')
    .slice(0, 24);
  return {
    notification: { name: 'Tracearr redacted alerts', event, update: false },
    discord: {
      color: 'F39C12',
      ids: { channel: BigInt(config.channel) },
      text: {
        title: isTest ? `Delivery test · ${rule.name}` : rule.name,
        fields: [
          { title: 'Severity', text: 'Warning', inline: true },
          { title: 'Time (UTC)', text: timestamp, inline: true },
        ],
      },
    },
  };
}

async function readPacket(request) {
  const chunks = [];
  let bytes = 0;
  for await (const chunk of request) {
    bytes += chunk.length;
    if (bytes > MAX_BODY_BYTES) throw new Error('Body exceeds limit');
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks));
}

async function sendToNotifiarr(key, notification) {
  // Discord snowflakes exceed Number.MAX_SAFE_INTEGER. Preserve the exact numeric ID.
  const body = JSON.stringify(notification, (_name, value) =>
    typeof value === 'bigint' ? JSON.rawJSON(value.toString()) : value,
  );
  const response = await fetch(`https://notifiarr.com/api/v1/notification/passthrough/${key}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    redirect: 'error',
    signal: AbortSignal.timeout(7000),
    body,
  });
  const result = await response.json();
  if (
    !response.ok ||
    (result.result !== 'success' && result.details?.response !== 'Pass through payload processed.')
  ) {
    throw new Error('Notifiarr did not acknowledge the alert');
  }
}

async function main() {
  const config = loadConfig('/run/tracearr-alerts/config.json');
  const key = readFileSync('/run/tracearr-alerts/notifiarr-api-key', 'utf8').trim();
  if (!/^[A-Za-z0-9_-]{16,200}$/.test(key)) throw new Error('Invalid Notifiarr key');
  const server = createServer(async (request, response) => {
    response.setHeader('Connection', 'close');
    if (request.method === 'GET' && request.url === '/health') {
      response.writeHead(204).end();
      return;
    }
    if (request.method !== 'POST' || request.url !== '/alerts') {
      response.writeHead(404).end();
      return;
    }
    let packet;
    try {
      packet = await readPacket(request);
    } catch {
      response.writeHead(400).end();
      return;
    }
    if (packet?.event === 'test' && !packet.automation) {
      console.log('Tracearr destination connectivity test received');
      response.writeHead(204).end();
      return;
    }
    const notification = formatNotification(config, packet);
    if (!notification) {
      response.writeHead(422).end();
      return;
    }
    try {
      await sendToNotifiarr(key, notification);
      console.log(`Accepted by Notifiarr: ${notification.discord.text.title}`);
      response.writeHead(204).end();
    } catch {
      console.error('Tracearr alert delivery to Notifiarr failed');
      response.writeHead(502).end();
    }
  });
  server.requestTimeout = 5000;
  server.headersTimeout = 5000;
  server.listen(9099, '0.0.0.0');
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  await main();
}
