import assert from 'node:assert/strict';
import { test } from 'node:test';
import { formatNotification } from '../../scripts/tracearr-alert-relay.mjs';

const config = {
  channel: '90071992547409931',
  rules: {
    concurrent: '11111111-1111-4111-8111-111111111111',
    downgrade: '22222222-2222-4222-8222-222222222222',
  },
};
const cases = [
  ['concurrent', 'Remote concurrent streams', 'violation_detected'],
  ['downgrade', 'Remote 4K downgrade', 'stream_started'],
  ['downgrade', 'Remote 4K downgrade', 'violation_detected'],
];

for (const [kind, name, event] of cases) {
  test(`${name} redacts a ${event} event`, () => {
    const packet = {
      event,
      timestamp: '2026-12-03T15:00:00-06:00',
      automation: { id: config.rules[kind], name, message: 'private session text' },
      data: {
        user: { username: 'private viewer' },
        media: { title: 'private title' },
        violation: { details: { ip: '192.0.2.12' } },
      },
    };
    const payload = formatNotification(config, packet);
    assert.equal(payload.notification.update, false);
    assert.deepEqual(payload.discord, {
      color: 'F39C12',
      ids: { channel: 90071992547409931n },
      text: {
        title: name,
        fields: [
          { title: 'Severity', text: 'Warning', inline: true },
          { title: 'Time (UTC)', text: '2026-12-03T21:00:00.000Z', inline: true },
        ],
      },
    });
    assert.deepEqual(payload, formatNotification(config, { ...packet, data: {} }));
  });
}

test('unsubscribed events and invalid timestamps are rejected', () => {
  const packet = {
    event: 'violation_detected',
    timestamp: '2026-12-03T21:00:00Z',
    automation: { id: config.rules.concurrent, name: 'Remote concurrent streams' },
  };
  assert.equal(formatNotification(config, { ...packet, automation: undefined }), null);
  assert.equal(formatNotification(config, { ...packet, event: 'stream_started' }), null);
  assert.equal(formatNotification(config, { ...packet, timestamp: 'invalid' }), null);
});

test('availability, devices and updates use one redacted route with distinct events', () => {
  const cases = [
    ['serverDown', 'Server down', 'server_down', 'Plex server unavailable'],
    ['serverUp', 'Server back up', 'server_up', 'Plex server restored'],
    ['newDevice', 'New device', 'new_device', 'New Plex playback device'],
    ['serverUpdate', 'Plex server update', 'server_update_available', 'Plex server update'],
    ['tracearrUpdate', 'Tracearr update', 'tracearr_update_available', 'Tracearr update'],
  ];
  const seen = new Set();
  for (const [key, name, event, title] of cases) {
    const extended = { ...config, rules: { ...config.rules, [key]: '33333333-3333-4333-8333-333333333333' } };
    const packet = {
      event,
      timestamp: '2026-12-04T09:00:00Z',
      automation: { id: extended.rules[key], name, title: 'Delivery test', message: 'sensitive' },
      data: { serverName: 'sensitive', device: { name: 'sensitive' }, releaseUrl: 'sensitive' },
    };
    const result = formatNotification(extended, packet);
    assert.equal(result.discord.text.title, `Delivery test · ${title}`);
    assert.equal(result.notification.update, false);
    assert.deepEqual(result, formatNotification(extended, { ...packet, data: {} }));
    assert.equal(formatNotification(config, packet), null);
    assert.equal(formatNotification(extended, { ...packet, automation: { ...packet.automation, name: 'unknown' } }), null);
    seen.add(result.notification.event);
  }
  assert.equal(seen.size, cases.length);
});
