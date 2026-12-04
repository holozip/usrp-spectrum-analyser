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
      <Fields fields={[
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
      ]} />
      <p className="output-verified">
        {item.source.fcs_kind === 'checksum' ? 'Checksum verified' : 'CRC verified'}
        {item.source.spectral_inversion && ' · Inverted IQ'}
      </p>
      <details className="output-raw"><summary>Frame bytes</summary><pre>{item.source.raw_hex}</pre></details>
    </>}
    {item.type === 'airband' && <AirbandDetails item={item} playback={playback} retained={retained} />}
  </div>;
}
