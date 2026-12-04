import assert from 'node:assert/strict';
import test from 'node:test';
import {burstFskRecords, pagerRecords} from '../src/outputRecords.js';

const page = {id: 1, received_at: '2026-11-29T21:00:48Z', frequency_hz: 153350000,
  address: 12344, protocol: 'POCSAG', baud: 2400, kind: 'numeric', function: 0};
const numericText = '1399]865U61 2602169--364388]5]93-14-20913- 6.795]0.13.U 3]53';

test('pager output offers a plausible seven-bit reading alongside the original numeric payload', () => {
  const [record] = pagerRecords([{...page, text: numericText}]);
  assert.equal(record.alternate, '12:45-01 Bench test - Filter check');
  assert.equal(record.source.text, numericText);
  assert.equal(record.title, numericText);
  assert.equal(record.kind, 'Numeric');
  assert.match(record.search, /filter check/);
});

test('pager output handles line breaks and POCSAG text padding', () => {
  const [twoLines, terminated] = pagerRecords([
    {...page, text: '2-0[87-029793 4] U2688]2[87-0.9795]9]03U10000'},
    {...page, id: 2, text: '4-2[ 9]02279-]9]179142[23 [-27.[ 142[2789 9[100000'},
  ]);
  assert.equal(twoLines.alternate, 'Rack ready\nCheck serial');
  assert.equal(terminated.alternate, 'Test device reports ready');
});

test('pager output accepts a short time and code with no alphabetic words', () => {
  const [record] = pagerRecords([{...page, text: '1UU9]465U61 6602.1]262300'}]);
  assert.equal(record.alternate, '17:25-03 4812');
});

test('pager output omits alternate text for ordinary numbers and implausible reinterpretations', () => {
  const variants = [
    {text: '1234567890'},
    {text: '01234 56789 01234 56789  '},
    {text: '[123] 456-7890 U00123.0  '},
    {text: ']0-.03.8U9-75[85511[[8U81-060384800'},
    {text: '8- .694 43]5551-9671U3.028 40535298'},
    {text: '2U 9]]65U61 6602.1]262300'},
    {text: '1UU9]465U61 6602.1]2623 3'},
    {text: numericText.slice(0, -1)},
    {text: numericText.replace('U', 'X')},
    {text: numericText, protocol: 'FLEX'},
    {text: numericText, kind: 'alpha'},
    {text: '', kind: 'tone_only'},
  ];
  const records = pagerRecords(variants.map((variant, id) => ({...page, id, ...variant})));
  assert.deepEqual(records.map(record => record.alternate), variants.map(() => null));
});

test('burst FSK output can filter by report or reply and the full slot byte', () => {
  const packet = {id: 1, received_at: '2026-12-04T18:00:00Z', frequency_hz: 868050000,
    mode: 'fsk_4800', prefix: '49ED'};
  const [reply, generic] = burstFskRecords([
    {...packet, packet_role: 'reply', slot_byte: '41'}, {...packet, id: 2},
  ]);
  assert.equal(reply.title, 'Reply · 49ED');
  assert.match(reply.summary, /Slot 41/);
  assert.match(reply.search, /reply.*slot 41/);
  assert.equal(generic.title, '2DD4 frame · 49ED');
});

test('2 kbit/s FSK reports show explicitly labeled estimates', () => {
  const frame = {id: 1, received_at: '2026-12-04T18:00:00Z', frequency_hz: 868365000,
    mode: 'fsk_2000', prefix: 'ADBA', fcs_kind: 'checksum', fcs: '10'};
  const [packet, reply] = burstFskRecords([
    {...frame, packet_role: 'report', estimated_temperature_c: 18.2, estimated_battery_voltage_v: 2.9},
    {...frame, id: 2, packet_role: 'reply'},
  ]);
  assert.equal(packet.title, 'Report · ADBA');
  assert.equal(packet.facet, '2DD4 FSK · 2 kbit/s');
  assert.match(packet.summary, /Estimated temperature 18\.2 °C/);
  assert.match(packet.summary, /Estimated battery voltage 2\.90 V/);
  assert.match(packet.summary, /Checksum verified/);
  assert.doesNotMatch(reply.summary, /Estimated/);
});

test('Honeywell RAMSES output identifies both devices and marks opaque payloads', () => {
  const packet = {
    id: 1, received_at: '2026-01-02T18:10:00Z', frequency_hz: 868301000, mode: 'ramses',
    opcode: '0008', message_name: 'Relay demand', verb: 'I', fcs_kind: 'checksum',
    source: '31:012345', destination: '08:023456', payload_opaque: true,
  };
  const [record, zero, unrecognized] = burstFskRecords([
    {...packet, packet_counter: 0xE0}, {...packet, id: 2, packet_counter: 0}, {...packet, id: 3},
  ]);
  assert.equal(record.facet, 'Honeywell RAMSES');
  assert.equal(record.title, 'Relay demand · 0008');
  assert.match(record.summary, /31:012345 → 08:023456.*Counter 0xE0.*Opaque payload.*Checksum verified/);
  assert.equal(zero.packetCounter, '0x00');
  assert.doesNotMatch(unrecognized.summary, /Counter/);
  assert.match(record.search, /honeywell ramses/);
});
