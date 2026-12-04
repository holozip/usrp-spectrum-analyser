import {OUTPUT_TYPES} from './outputRecords.js';
import {TelemetryPacketFields} from './TelemetryOutput.jsx';

const fullTime = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'medium', timeStyle: 'medium', hourCycle: 'h23', timeZone: 'UTC',
});

function Fields({fields}) {
  return <dl className="output-fields">
    {fields.map(([name, value], index) => value != null && value !== '' &&
      <div key={`${name}-${index}`}><dt>{name}</dt><dd>{value}</dd></div>)}
  </dl>;
}

function AcarsDetails({message}) {
  const {first, header, fields, body, joinedPayload, missingStart, more, parts, receptions,
    protocol, checksumVerified, partialDecode} = message;
  const retries = receptions.length - parts.length;
  return <>
    {(missingStart || more || partialDecode) && <p className="output-attention">
      {[missingStart && 'Earlier block missing', more && 'More blocks follow', partialDecode && 'Partial decode']
        .filter(Boolean).join(' · ')}
    </p>}
    <Fields fields={[
      ['Flight', header?.flight], ['Aircraft', first.aircraft], ['ACARS label', first.label],
      ['Message', header && (parts.length > 1 ? header.sequence : header.sequence + header.part)],
      ['Protocol', protocol], ['Blocks', parts.length > 1 ? parts.length : null], ['Retries', retries || null],
    ]} />
    {fields.length > 0 && <Fields fields={fields} />}
    {fields.length === 0 && body?.trim() && <p className="output-message">{body}</p>}
    {checksumVerified && <p className="output-verified">Payload checksum verified</p>}
    <details className="output-raw">
      <summary>Raw text</summary>
      {joinedPayload && <div>
        <strong>Joined payload</strong>
        <pre>{joinedPayload}</pre>
      </div>}
      {receptions.map(({block, part, retry}) => <div key={block.id}>
        <p className="output-raw-meta">
          {part && <strong>{part}</strong>}
          <span>Block ID {block.block_id || '—'}</span>
          {block.mode && <span>Mode {block.mode}
            {block.mode === '2' && /^\d$/.test(block.block_id) && ' · VHF Category A downlink'}</span>}
          <time dateTime={block.received_at}>{fullTime.format(new Date(block.received_at))} UTC</time>
          {retry && <span>Retry</span>}
        </p>
        <pre>{block.text || 'No message text'}</pre>
      </div>)}
    </details>
  </>;
}

function AirbandDetails({item, playback, retained}) {
  const clip = item.source;
  return <>
    <div className="output-recording">
      <button type="button" disabled={!retained} onClick={() => playback.replay(clip)}>Play recording</button>
      <span>{item.duration}{clip.incomplete && ' · Interrupted'}</span>
    </div>
    {clip.transcript && <div className="output-transcript">
      <h4>Machine transcript</h4>
      <p className="output-message">{clip.transcript}</p>
    </div>}
    {(item.status || !clip.transcript) && <p className="output-meta">{item.status || 'Transcript unavailable'}</p>}
  </>;
}

const RAMSES_LABELS = {
  datetime: 'Device date and time', is_daylight_saving: 'Daylight saving', oem_code: 'OEM code',
  boolean_cc: 'Parameter CC (meaning unknown)', date_1: 'Device date 1', date_2: 'Device date 2',
  ch_setpoint: 'Central heating setpoint', dhw_idx: 'Hot water index', dhw_index: 'Hot water index', co2_level: 'CO₂ level',
};
const RAMSES_UNITS = {
  setpoint: '°C', temperature: '°C', max_flow_setpoint: '°C', min_flow_setpoint: '°C',
  ch_setpoint: '°C', valve_run_time: 's', pump_run_time: 's', cycle_countdown: 's',
  actuator_countdown: 's', remaining_seconds: 's', co2_level: 'ppm',
};
const RAMSES_FRACTIONS = new Set(['relay_demand', 'heat_demand', 'modulation_level', 'max_rel_modulation',
  'exhaust_fan_speed', 'supply_fan_speed']);

function ramsesLabel(key) {
  const words = key.replace(/^_+/, '').replaceAll('_', ' ');
  return RAMSES_LABELS[key] ?? (words ? words[0].toUpperCase() + words.slice(1) : key);
}

function ramsesValue(key, value) {
  if (value == null) return 'Unavailable';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (Array.isArray(value)) return value.map(item => ramsesValue(key, item)).join(', ');
  if (typeof value === 'object') {
    return Object.entries(value).map(([name, item]) => `${ramsesLabel(name)} ${ramsesValue(name, item)}`).join(' · ');
  }
  if (typeof value === 'number' && RAMSES_FRACTIONS.has(key)) return `${+(value * 100).toFixed(2)}%`;
  return typeof value === 'number' && RAMSES_UNITS[key] ? `${value} ${RAMSES_UNITS[key]}` : value;
}

function RamsesFields({packet, packetCounter}) {
  const zoneTemperatures = readings => readings?.map(({zone, celsius}) =>
    `Zone ${zone} · ${celsius.toFixed(2)} °C`).join(', ');
  const decoded = packet.decoded_payload;
  const entries = Array.isArray(decoded) ? decoded : decoded ? [decoded] : [];
  const destination = packet.destination === '63:262142' ? `${packet.destination} (all devices)` : packet.destination;
  return <>
    <Fields fields={[
      ['Protocol', packet.ramses_variant], ['Air header', packet.air_header], ['Frame header', packet.frame_header],
      ['Header parameters', packet.header_parameters_hex], ['Verb', packet.verb_name ?? packet.verb], ['Opcode', packet.opcode],
      ['Source', packet.source], ['Destination', destination], ['Device model', packet.device_model],
      ['Packet counter (low byte)', packetCounter], ['Packet sequence (interpreted)', packet.packet_sequence == null
        ? null : `0x${packet.packet_sequence.toString(16).toUpperCase().padStart(4, '0')}`],
      ['Zone setpoint', !decoded ? zoneTemperatures(packet.setpoints_c) : null],
      ['Zone temperature', !decoded ? zoneTemperatures(packet.temperatures_c) : null],
      ['Relay demand', !decoded && packet.relay_demand_percent != null ? `${packet.relay_demand_percent}%` : null],
      ['Payload bytes', packet.payload_bytes], ['Protected prefix', packet.protected_prefix_hex],
      ['Payload status', {raw: 'Raw bytes', request: 'Request without decoded arguments'}[packet.payload_status]],
      [packet.payload_opaque ? 'Opaque payload' : 'Payload', packet.protected_body_hex ?? packet.payload_hex],
      ['Checksum', packet.fcs], ['Carrier offset', `${packet.carrier_offset_hz.toLocaleString()} Hz`],
    ]} />
    {entries.length > 0 && <section aria-label="Decoded payload">
      <h4>Decoded payload</h4>
      {entries.map((entry, index) => <Fields key={index} fields={Object.entries(entry)
        .filter(([key]) => key !== 'description' || !packet.device_model)
        .map(([key, value]) => [ramsesLabel(key), ramsesValue(key, value)])} />)}
    </section>}
  </>;
}

export function OutputDetails({item, playback, retained}) {
  if (!item) return null;

  const page = item.type === 'pager' && item.source;
  // Pager text belongs in the body, where line breaks and long messages can be read comfortably.
  const title = page ? `Capcode ${page.address}` : item.title;
  return <div className="output-detail-content">
    <span className="output-kind" data-type={item.type}>{OUTPUT_TYPES[item.type]}</span>
    <h3>{title}</h3>
    <p className="output-meta">
      <time dateTime={item.timestamp}>{fullTime.format(item.time)} UTC</time>
      <span>{item.type === 'airband' ? 'RF carrier ' : ''}{item.frequency}</span>
    </p>
    {!retained && <p className="output-attention">This item has left the receiver buffer.</p>}
    {page && <>
      <p className="output-message">{page.text.trim() ? page.text : item.kind}</p>
      {item.alternate && <div className="output-transcript">
        <h4>Possible alphanumeric reading</h4>
        <p className="output-message">{item.alternate}</p>
      </div>}
      <Fields fields={[
        ['Protocol', item.protocol], ['Message type', page.text.trim() ? item.kind : null], ['Function', page.function],
      ]} />
    </>}
    {item.type === 'acars' && <AcarsDetails message={item.source} />}
    {item.type === 'telemetry' && <TelemetryPacketFields packet={item.source} />}
    {item.type === 'burst_fsk' && <>
      {item.source.mode === 'ramses' ? <RamsesFields packet={item.source} packetCounter={item.packetCounter} /> : <Fields fields={[
        ['Sync word', item.source.sync], [item.source.fcs_kind === 'checksum' ? 'Checksum' : 'FCS', item.source.fcs],
        ['PHY header', item.source.phr],
        ['Payload bytes', item.source.payload_bytes],
        ['Message type', item.source.message_type], ['Slot byte', item.source.slot_byte],
        ['Estimated temperature', item.estimatedTemperature],
        ['Estimated battery voltage', item.estimatedBatteryVoltage],
        ['Body bytes', item.source.body_hex], ['Extension byte', item.source.extension_byte],
        ['MAC source', item.source.source], ['MAC destination', item.source.destination],
        ['NWK originator', item.source.nwk_originator], ['NWK radius', item.source.nwk_radius],
        ['NWK security', item.source.nwk_secured ? 'Secured' : null],
        ['Carrier offset', `${item.source.carrier_offset_hz.toLocaleString()} Hz`],
      ]} />}
      <p className="output-verified">
        {item.source.fcs_kind === 'checksum' ? 'Checksum verified' : 'CRC verified'}
        {item.source.spectral_inversion && ' · Inverted IQ'}
      </p>
      <details className="output-raw"><summary>Frame bytes</summary><pre>{item.source.raw_hex}</pre></details>
    </>}
    {item.type === 'airband' && <AirbandDetails item={item} playback={playback} retained={retained} />}
  </div>;
}
