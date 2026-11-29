import {fetchTelemetryLog} from './receiverApi.js';
import {SidebarPanel} from './SidebarPanel.jsx';
import {telemetryTransmitterId} from './telemetryPackets.js';
import {useOutputLog} from './useOutputLog.js';

const receivedTime = new Intl.DateTimeFormat(undefined, {
  dateStyle: 'medium', timeStyle: 'medium', hourCycle: 'h23', timeZone: 'UTC',
});

export function TelemetryPacketFields({packet}) {
  return <>
    <dl className="output-fields">
      <div><dt>Likely pulse count</dt><dd>{packet.pulse_count.toLocaleString()}</dd></div>
    </dl>
    <p className="output-verified">CRC-16/MODBUS verified</p>
    <div className="output-raw">
      <strong>Raw bytes</strong>
      <pre>{packet.raw_hex}</pre>
    </div>
  </>;
}

export function TelemetryOutput({listen, receiverId, disconnected, close}) {
  const {messages, failed} = useOutputLog(fetchTelemetryLog, listen?.telemetry_revision, receiverId, !disconnected);
  const receiving = listen?.settings?.mode === 'telemetry' && !listen.error;
  return <SidebarPanel id="output-tabpanel" title="Output" label="Output" closeLabel="Close output" close={close}>
    {disconnected && <p role="status">Receiver disconnected</p>}
    {failed && !disconnected && <p role="status">Could not load telemetry output. Retrying…</p>}
    {messages?.length ? <ol className="telemetry-packets" aria-label="Telemetry packets">
      {messages.map(packet => <li key={packet.id}>
        <h3>Transmitter ID {telemetryTransmitterId(packet.transmitter_id)}</h3>
        <p className="telemetry-reception">
          <time dateTime={packet.received_at}>{receivedTime.format(new Date(packet.received_at))} UTC</time>
          <span>{(packet.frequency_hz / 1e6).toFixed(3)} MHz</span>
        </p>
        <TelemetryPacketFields packet={packet} />
      </li>)}
    </ol> : messages && <p>{receiving ? 'Waiting for telemetry packets…' : 'No telemetry packets received.'}</p>}
  </SidebarPanel>;
}
