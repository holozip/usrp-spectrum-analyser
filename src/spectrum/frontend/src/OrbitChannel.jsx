import {useEffect, useEffectEvent, useState} from 'react';
import {fitsCapture, MODES, settingsFromDraft, validSettings} from './channelSettings.js';
import {controlOrbitCapture} from './receiverApi.js';

export function OrbitPeer({hint, pending, open}) {
  return <section className="channel-output" aria-label="Orbit peer">
    <div className="channel-row-actions">
      <span>Observed {hint.peer_role} · <strong>{hint.peer_frequency_hz / 1e6} MHz</strong></span>
      <button type="button" disabled={pending} onClick={() => void open(hint.tuned_frequency_hz)}>
        {hint.peer_configured ? 'Open' : 'Add'} {hint.peer_role} channel
      </button>
    </div>
  </section>;
}

export function OrbitChannels({state, capture, pending, configure, manage}) {
  const [editor, setEditor] = useState(null);
  const {settings, additional_channels: channels = [], orbit_activity: carriers = [], max_orbit_channels: limit} = state;
  const {min, max} = MODES.vhf_qpsk;
  const editedFrequency = editor?.original;
  const existing = channels.find(channel => channel.frequency_hz === editedFrequency);
  const selection = editor && settingsFromDraft(editor.draft);
  const duplicate = selection && [settings, ...channels].some(channel =>
    channel.frequency_hz !== editedFrequency && channel.frequency_hz === selection.frequency_hz);
  const ready = Boolean(selection && validSettings(selection) && fitsCapture(selection, capture) && !duplicate
    && (editedFrequency == null ? channels.length + 1 < limit : existing));
  const changed = existing && (selection.frequency_hz !== existing.frequency_hz || selection.filter_hz !== existing.filter_hz);

  function open(channel) {
    const draft = channel ?? {...settings, frequency_text: ''};
    setEditor({original: channel?.frequency_hz, draft});
  }

  function edit(field, value) {
    setEditor({...editor, draft: {...editor.draft, [field]: value}, failed: false});
  }

  async function add(event) {
    event.preventDefault();
    if (!existing && ready && !pending && await configure(settings, [...channels, selection])) setEditor(null);
  }

  const apply = useEffectEvent(async editToApply => {
    if (!ready || !changed || editor !== editToApply) return;
    const result = await configure(settings, channels.map(channel => channel === existing ? selection : channel));
    setEditor(current => {
      if (!current || current.original !== editToApply.original) return current;
      if (result) return {...current, original: selection.frequency_hz};
      return result === false && current === editToApply ? {...current, failed: true} : current;
    });
  });

  useEffect(() => {
    if (!manage || !ready || !changed || pending || editor.failed) return;
    const timer = setTimeout(() => void apply(editor), 250);
    return () => clearTimeout(timer);
  }, [manage, ready, changed, pending, editor]);

  async function remove() {
    if (await configure(settings, channels.filter(channel => channel !== existing))) setEditor(null);
  }

  return <>
    <table className="orbit-activity" aria-label="Orbit carrier activity">
      <thead><tr>
        <th scope="col">Channel (MHz)</th>
        <th scope="col">CRC OK</th>
        <th scope="col">Data</th>
        <th scope="col">64-QAM</th>
        <th scope="col">Undecoded</th>
      </tr></thead>
      <tbody>{carriers.map(carrier => {
        const frequency = carrier.frequency_hz;
        const channel = channels.find(channel => channel.frequency_hz === frequency);
        return <tr key={frequency}>
          <th scope="row">{channel ? <>
            <button type="button" className="orbit-channel-edit" disabled={pending}
              aria-label={`Edit ${frequency / 1e6} MHz channel`} onClick={() => open(channel)}>
              {frequency / 1e6}
            </button>
            {!fitsCapture(channel, capture) && <small>Waiting for IQ</small>}
          </> : frequency / 1e6}</th>
          <td>{carrier.verified.toLocaleString()}</td>
          <td>{carrier.data.toLocaleString()}</td>
          <td>{carrier.qam64.toLocaleString()}</td>
          <td>{carrier.undecoded.toLocaleString()}</td>
        </tr>;
      })}</tbody>
    </table>
    {manage && (limit == null ? <p>Restart the receiver to enable adding Orbit channels.</p>
      : editor ? <form className="channel-form orbit-channel-form" aria-label={existing ? 'Edit Orbit channel' : 'Add Orbit channel'}
      onSubmit={add}>
      <label>Channel frequency (MHz)<input type="number" min="70" max="6000" step="0.000001"
        required value={editor.draft.frequency_text ?? editor.draft.frequency_hz / 1e6}
        onChange={event => edit('frequency_text', event.target.value)} /></label>
      <label>Channel filter (kHz)<input type="number" min={min / 1000} max={max / 1000} step="0.001"
        required value={editor.draft.filter_text ?? editor.draft.filter_hz / 1000}
        onChange={event => edit('filter_text', event.target.value)} /></label>
      {duplicate && <p>Choose a different frequency for each channel.</p>}
      {validSettings(selection) && !fitsCapture(selection, capture) && <p>The channel must fit in the current IQ capture.</p>}
      <div className="orbit-capture-actions">
        {!existing && <button type="submit" disabled={pending || !ready}>Add Orbit channel</button>}
        <button type="button" disabled={pending} onClick={() => setEditor(null)}>{existing ? 'Done' : 'Cancel'}</button>
        {existing && <button type="button" disabled={pending} onClick={() => void remove()}>Remove channel</button>}
      </div>
    </form> : <div className="orbit-capture-actions">
      <button type="button" disabled={pending || !capture || channels.length + 1 >= limit}
        onClick={() => open(null)}>Add Orbit channel</button>
      {channels.length > 0 && <button type="button" disabled={pending}
        onClick={() => void configure(channels[0], channels.slice(1))}>
        Remove {settings.frequency_hz / 1e6} MHz channel
      </button>}
    </div>)}
  </>;
}

export function OrbitCapture({capture, revision, orbitGeneration, carriers = [], canStart, confirm}) {
  const [pending, setPending] = useState(null);
  const [error, setError] = useState(null);
  const status = capture?.status ?? 'idle';
  const recording = status === 'recording';
  const stopping = status === 'stopping';
  const filename = capture?.filename;
  const count = capture?.records;
  const captured = capture?.channels ?? [];
  const live = recording || stopping;
  const current = carriers.map(carrier => carrier.frequency_hz);
  const frequencies = current.map(frequency => frequency / 1e6).join(', ');
  const nextDiffers = current.length !== captured.length
    || current.some((frequency, index) => frequency !== captured[index].frequency_hz);

  async function run(action) {
    setPending(action);
    setError(null);
    try {
      const result = await controlOrbitCapture(action, action === 'start' ? {revision, orbitGeneration} : undefined);
      if (action !== 'open') confirm('listen', result);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setPending(null);
    }
  }

  return <section className="channel-output orbit-capture" aria-labelledby="orbit-capture-label">
    <h3 id="orbit-capture-label">Packet capture</h3>
    <p>All configured Orbit channels share one PCAPNG. Changing an Orbit channel finalizes the recording.</p>
    {captured.length > 0 && <table className="orbit-activity" aria-label={live ? 'Recording channels' : 'Last capture channels'}>
      <thead><tr><th scope="col">{live ? 'Recording (MHz)' : 'Last capture (MHz)'}</th>
        <th scope="col">Records written</th></tr></thead>
      <tbody>{captured.map(channel => <tr key={channel.frequency_hz}>
        <th scope="row">{channel.frequency_hz / 1e6}</th><td>{channel.records.toLocaleString()}</td>
      </tr>)}</tbody>
    </table>}
    {frequencies && (!captured.length || (!live && nextDiffers)) && <p>
      {live ? 'Recording channels' : 'Next capture'} · {frequencies} MHz
    </p>}
    <div className="orbit-capture-actions">
      <button type="button" disabled={Boolean(pending) || stopping || (!recording && !canStart)}
        onClick={() => void run(recording ? 'stop' : 'start')}>
        {recording || stopping ? 'Stop capture' : 'Start capture'}
      </button>
      {filename && <button type="button" disabled={Boolean(pending)} onClick={() => void run('open')}>
        Open in Wireshark
      </button>}
    </div>
    {status !== 'idle' && status !== 'error' && <p>
      {recording ? 'Recording' : stopping ? 'Saving capture…'
        : filename?.endsWith('.recovered.pcapng') ? 'Partial capture recovered' : 'Capture saved'}
      {count != null && !stopping && ` · ${count.toLocaleString()} ${count === 1 ? 'record' : 'records'}`}
    </p>}
    {filename && <div className="orbit-capture-file" title={filename}>{live && 'Previous capture · '}{filename}</div>}
    <div className="orbit-capture-actions">
      {filename && <a href="/api/listen/orbit-capture.pcapng" download>Download PCAPNG</a>}
      <a href="/api/listen/orbit-ln.lua" download>Wireshark definitions (.lua)</a>
    </div>
    {(error || capture?.error) && <p className="input-error" role="alert">{error || capture.error}</p>}
  </section>;
}
