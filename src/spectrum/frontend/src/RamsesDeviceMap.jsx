import {useEffect, useId, useState} from 'react';
import {fetchRamsesDevices} from './receiverApi.js';
import './ramsesDeviceMap.css';

const utc = new Intl.DateTimeFormat(undefined, {
  day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit', second: '2-digit',
  hourCycle: 'h23', timeZone: 'UTC',
});
const shortUtc = new Intl.DateTimeFormat(undefined, {
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: 'UTC',
});

function DeviceTime({stamp}) {
  return stamp ? <time dateTime={stamp}>{utc.format(new Date(stamp))} UTC</time> : '—';
}

function DeviceTimeline({device, currentMinute, minutes}) {
  const counts = new Map(device.recent_minutes);
  const start = currentMinute - minutes + 1;
  const buckets = Array.from({length: minutes}, (_, index) => {
    const minute = start + index;
    return {minute, count: counts.get(minute) ?? 0};
  });
  const max = Math.max(1, ...buckets.map(({count}) => count));
  const total = buckets.reduce((sum, {count}) => sum + count, 0);
  return <div className="ramses-timeline">
    <div className="ramses-timeline-bars" role="img" aria-label={`${total} transmitted packets in the last ${minutes} minutes`}
      style={{gridTemplateColumns: `repeat(${minutes}, minmax(0, 1fr))`}}>
      {buckets.map(({minute, count}) => <span key={minute}
        title={`${shortUtc.format(minute * 60_000)} UTC · ${count} transmitted packets`}>
        <span style={{height: count ? `${Math.max(10, 100 * count / max)}%` : 0}} />
      </span>)}
    </div>
    <div className="ramses-timeline-labels">
      <span>{shortUtc.format(start * 60_000)} UTC</span><span>{shortUtc.format(currentMinute * 60_000)} UTC</span>
    </div>
  </div>;
}

export function RamsesDeviceMap({channelId}) {
  const deviceSelectId = useId();
  const timeSelectId = useId();
  const [activity, setActivity] = useState(null);
  const [error, setError] = useState(false);
  const [selected, setSelected] = useState('');
  const [minutes, setMinutes] = useState(60);

  useEffect(() => {
    const controller = new AbortController();
    let retry;
    async function refresh() {
      try {
        const data = await fetchRamsesDevices(channelId, controller.signal);
        if (!controller.signal.aborted) {
          setActivity(data);
          setError(false);
        }
      } catch {
        if (!controller.signal.aborted) setError(true);
      }
      if (!controller.signal.aborted) retry = setTimeout(refresh, 3000);
    }
    void refresh();
    return () => { controller.abort(); clearTimeout(retry); };
  }, [channelId]);

  const devices = activity?.devices ?? [];
  const device = devices.find(row => row.address === selected);
  const links = (activity?.links ?? []).filter(link => !device
    || link.source === device.address || link.destination === device.address);

  return <section className="ramses-device-map" aria-label="RAMSES device map">
    <div className="ramses-map-heading">
      <h3>RAMSES device map</h3>
      {activity && <span>{devices.length} {devices.length === 1 ? 'device' : 'devices'} · {activity.packet_count.toLocaleString()} packets</span>}
    </div>
    {activity && <p className="ramses-map-era">Since <DeviceTime stamp={activity.started_at} /></p>}
    {error && <p role="status">Device history is temporarily unavailable.</p>}
    {!error && !activity && <p role="status">Loading device history…</p>}
    {activity && devices.length === 0 && <p>Waiting for checksum-verified RAMSES traffic.</p>}
    {devices.length > 0 && <>
      <div className="ramses-device-select">
        <label htmlFor={deviceSelectId}>Device</label>
        <select id={deviceSelectId} value={device?.address ?? ''} onChange={event => setSelected(event.target.value)}>
          <option value="">All observed devices</option>
          {devices.map(row => <option key={row.address} value={row.address}>{row.address}
            {row.device_model || row.device_type ? ` · ${row.device_model || row.device_type}` : ''}</option>)}
        </select>
      </div>
      {device ? <>
        <dl className="output-fields">
          <div><dt>Type by address</dt><dd>{device.device_type || 'Unknown device type'}</dd></div>
          {device.device_model && <div><dt>Reported model</dt><dd>{device.device_model}</dd></div>}
          <div><dt>First observed</dt><dd><DeviceTime stamp={device.first_seen} /></dd></div>
          <div><dt>Last observed</dt><dd><DeviceTime stamp={device.last_seen} /></dd></div>
          <div><dt>Last transmission</dt><dd><DeviceTime stamp={device.last_transmitted_at} /></dd></div>
          <div><dt>Transmitted</dt><dd>{device.transmitted}</dd></div>
          <div><dt>Addressed to device</dt><dd>{device.addressed}</dd></div>
          {device.zones.length > 0 && <div><dt>Reported zone indexes</dt><dd>{device.zones.join(', ')}</dd></div>}
          {device.messages.length > 0 && <div><dt>Transmitted messages</dt><dd>
            <ul className="ramses-message-types">
              {device.messages.map(({verb, opcode, name, count}) =>
                <li key={`${verb}-${opcode}`}>{name} · {verb} {opcode} ({count})</li>)}
            </ul></dd></div>}
        </dl>
        <div className="ramses-device-select">
          <label htmlFor={timeSelectId}>Transmission history</label>
          <select id={timeSelectId} value={minutes} onChange={event => setMinutes(Number(event.target.value))}>
            <option value="15">Last 15 minutes</option><option value="60">Last hour</option>
          </select>
        </div>
        <DeviceTimeline device={device} currentMinute={activity.current_minute} minutes={minutes} />
      </> : <ul className="ramses-map-devices" aria-label="Observed devices">
        {devices.map(row => <li key={row.address}>
          <button type="button" onClick={() => setSelected(row.address)}>{row.address}</button>
          <span>{row.device_model || row.device_type || 'Unknown device type'}</span>
          <span>{row.transmitted} sent</span>
        </li>)}
      </ul>}
      <h4>Observed links</h4>
      {links.length ? <ul className="ramses-map-links" aria-label="Observed links">
        {links.map(link => <li key={`${link.source}-${link.destination}`}>
          <span><button type="button" onClick={() => setSelected(link.source)}>{link.source}</button>
            {' → '}<button type="button" onClick={() => setSelected(link.destination)}>{link.destination}</button></span>
          <span title={`First observed ${utc.format(new Date(link.first_seen))} UTC`}>{link.packets} packets</span>
          <DeviceTime stamp={link.last_seen} />
        </li>)}
      </ul> : <p>Waiting for traffic with a device destination.</p>}
    </>}
  </section>;
}
