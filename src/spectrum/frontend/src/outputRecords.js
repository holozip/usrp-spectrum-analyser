import {assembleAcarsMessages} from './acarsMessages.js';
import {telemetryTransmitterId} from './telemetryPackets.js';

export const OUTPUT_TYPES = {
  all: 'All', pager: 'Pager', acars: 'ACARS', telemetry: 'Telemetry', burst_fsk: 'Burst FSK', airband: 'Airband',
};

export const TRANSCRIPT_STATUS = {
  pending: 'Transcribing…',
  no_speech: 'No confident transcript',
  unclear: 'Possible speech, words unclear',
  uncertain: 'Low-confidence transcript',
  failed: 'Transcript unavailable',
};

const PAGE_KINDS = {alpha: 'Alphanumeric', numeric: 'Numeric', skyper: 'Skyper', tone_only: 'Tone only'};
// multimon-ng's numeric display characters in transmitted nibble order.
const POCSAG_NUMERIC = '084 2.6]195-3U7[';

function alternatePagerText(page) {
  if (page.protocol !== 'POCSAG' || page.kind !== 'numeric') return null;
  const numeric = page.text;
  if (numeric.length < 20 || numeric.length % 5 || (numeric.match(/[^0-9 ]/g)?.length ?? 0) < 3) return null;

  const nibbles = Array.from(numeric, character => POCSAG_NUMERIC.indexOf(character));
  if (nibbles.includes(-1)) return null;
  // The numeric display preserves all four bits. Repack them in seven-bit, LSB-first order.
  const bits = nibbles.map(value => value.toString(2).padStart(4, '0')).join('');
  const codes = bits.match(/[01]{7}/g).map(word => parseInt([...word].reverse().join(''), 2));
  while ([0, 3, 4].includes(codes.at(-1))) codes.pop();
  if (codes.some(code => code === 127 || (code < 32 && ![9, 10, 13].includes(code)))) return null;

  const alternate = String.fromCharCode(...codes).trim();
  // Short pages can carry a time and numeric code without any words.
  if (/^(?:[01]\d|2[0-3]):[0-5]\d-\d{2}[ \t]+\d{4}$/.test(alternate)) return alternate;
  const words = alternate.split(/\s+/).filter(word => /^[a-z]{2,}[.,!?]?$/i.test(word));
  const wordLetters = words.join('').replace(/[^a-z]/gi, '').length;
  return words.length >= 3 && wordLetters * 2 >= alternate.replace(/\s/g, '').length ? alternate : null;
}

export function frequencyMhz(hz, digits) {
  return (digits == null ? hz / 1e6 : (hz / 1e6).toFixed(digits)) + ' MHz';
}

function record(type, source, receiverId, timestamp, details, extraTerms = []) {
  const time = Date.parse(timestamp);
  return {
    id: `${receiverId ?? ''}:${type}:${source.id ?? source.first.id}`, type, time, timestamp, source, ...details,
    search: [OUTPUT_TYPES[type], details.title, details.summary, details.frequency, ...extraTerms].join(' ').toLowerCase(),
  };
}

export function pagerRecords(messages, receiverId) {
  return (messages ?? []).map(page => {
    const kind = PAGE_KINDS[page.kind] ?? page.kind.replaceAll('_', ' ');
    const protocol = [page.protocol, page.baud].filter(value => value != null).join(' ');
    const alternate = alternatePagerText(page);
    return record('pager', page, receiverId, page.received_at, {
      title: page.text.trim() || kind,
      summary: `Capcode ${page.address} · ${protocol}`,
      facet: page.protocol,
      frequency: frequencyMhz(page.frequency_hz),
      kind, protocol, alternate, toneOnly: page.kind === 'tone_only',
    }, [kind, page.function, alternate]);
  });
}

export function acarsRecords(blocks, receiverId) {
  return assembleAcarsMessages(blocks ?? []).map(message => {
    const {first, header, body, title, fields, protocol, receptions, missingStart, more} = message;
    const aircraft = first.aircraft || 'Unknown aircraft';
    const identity = [header?.flight, first.aircraft, `Label ${first.label}`];
    if (missingStart) identity.push('Earlier block missing');
    if (more) identity.push('More blocks follow');
    return record('acars', message, receiverId, receptions.at(-1).block.received_at, {
      title, summary: identity.filter(Boolean).join(' · '), facet: first.label, aircraft,
      frequency: frequencyMhz(first.frequency_hz, 4),
    }, [body, header?.sequence, protocol, first.frequency_hz / 1e6, ...fields.flat(),
      ...receptions.map(({block}) => block.text)]);
  });
}

export function telemetryRecords(packets, receiverId) {
  return (packets ?? []).map(packet => {
    return record('telemetry', packet, receiverId, packet.received_at, {
      title: `Transmitter ID ${telemetryTransmitterId(packet.transmitter_id)}`,
      summary: `Likely pulse count ${packet.pulse_count.toLocaleString()}`,
      frequency: frequencyMhz(packet.frequency_hz, 3),
    }, [packet.transmitter_id, packet.pulse_count, packet.raw_hex, 'CRC verified']);
  });
}

export function burstFskRecords(packets, receiverId) {
  return (packets ?? []).map(packet => {
    const frequency = frequencyMhz(packet.frequency_hz, 3);
    const integrity = packet.fcs_kind === 'checksum' ? 'Checksum verified' : 'CRC verified';
    if (packet.mode === 'ramses') {
      const protocol = 'Honeywell RAMSES';
      const route = [packet.source, packet.destination].filter(Boolean).join(' → ');
      const packetCounter = Number.isInteger(packet.packet_counter)
        ? `0x${packet.packet_counter.toString(16).toUpperCase().padStart(2, '0')}` : null;
      return record('burst_fsk', packet, receiverId, packet.received_at, {
        title: `${packet.message_name} · ${packet.opcode}`,
        summary: [frequency, route, packet.verb, packetCounter && `Counter ${packetCounter}`,
          packet.device_model, packet.payload_opaque && 'Opaque payload', integrity]
          .filter(Boolean).join(' · '),
        frequency, facet: protocol, packetCounter,
      }, [protocol, packet.verb_name, packet.raw_hex, packet.source, packet.destination,
        JSON.stringify(packet.decoded_payload)]);
    }
    const zigbee = packet.mode === 'zigbee_100k';
    const protocol = zigbee ? 'GB Smart Energy Zigbee' : packet.mode === 'fsk_2000' ? '2DD4 FSK · 2 kbit/s' : '2DD4 FSK';
    const role = {report: 'Report', reply: 'Reply'}[packet.packet_role];
    const slot = packet.slot_byte ? `Slot ${packet.slot_byte}` : null;
    const estimatedTemperature = Number.isFinite(packet.estimated_temperature_c)
      ? `${packet.estimated_temperature_c.toFixed(1)} °C` : null;
    const estimatedBatteryVoltage = Number.isFinite(packet.estimated_battery_voltage_v)
      ? `${packet.estimated_battery_voltage_v.toFixed(2)} V` : null;
    const fskTitle = [role || '2DD4 frame', packet.prefix].filter(Boolean).join(' · ');
    return record('burst_fsk', packet, receiverId, packet.received_at, {
      title: zigbee ? (packet.pan ? `Zigbee PAN ${packet.pan}` : 'Zigbee frame') : fskTitle,
      summary: [frequency, slot,
        estimatedTemperature && `Estimated temperature ${estimatedTemperature}`,
        estimatedBatteryVoltage && `Estimated battery voltage ${estimatedBatteryVoltage}`, integrity,
        packet.spectral_inversion && 'Inverted IQ'].filter(Boolean).join(' · '),
      frequency, facet: protocol,
      estimatedTemperature, estimatedBatteryVoltage,
    }, [protocol, role, slot, packet.source, packet.destination, packet.nwk_originator, packet.raw_hex, packet.fcs, integrity]);
  });
}

export function airbandRecords(transmissions, receiverId) {
  return (transmissions ?? []).map(clip => {
    const channel = (clip.channel_hz / 1e6).toFixed(3);
    const duration = `${clip.duration_seconds.toFixed(1)} s`;
    const status = TRANSCRIPT_STATUS[clip.transcript_status];
    return record('airband', clip, receiverId, clip.started_at, {
      title: `Channel ${channel}`, facet: channel, frequency: frequencyMhz(clip.frequency_hz, 5),
      summary: [duration, clip.incomplete && 'Interrupted', clip.transcript || status].filter(Boolean).join(' · '),
      duration, status,
    }, [clip.frequency_hz / 1e6, status]);
  });
}
