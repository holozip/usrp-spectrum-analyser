import {useEffect, useEffectEvent, useRef, useState} from 'react';
import {AirBandMonitor} from './BandMonitorPanel.jsx';
import {BroadcastDetails} from './BroadcastDetails.jsx';
import {createChannelAudio} from './channelAudio.js';
import {DabDetails} from './DabDetails.jsx';
import {
  BURST_FSK_MODES, fitsCapture, isAudioMode, isIqMode, MODES, NEW_CHANNEL_TAB, PRIMARY_CHANNEL_TAB, settingsFromDraft,
  validSettings,
} from './channelSettings.js';
import {OrbitChannels, OrbitCapture, OrbitPeer} from './OrbitChannel.jsx';
import {RamsesDeviceMap} from './RamsesDeviceMap.jsx';
import {SidebarPanel} from './SidebarPanel.jsx';
import {SidebarTabs, SidebarTabPanel} from './SidebarTabs.jsx';
import {AIRBAND_MODE, AIRBAND_RANGE} from './spectrumData.js';

function ChannelForm({draft, edit, pending, active, canStart, tune, iqViewWidth, label = 'Channel settings', submitLabel}) {
  const mode = draft.mode;
  const preset = MODES[mode];
  const airband = mode === AIRBAND_MODE;
  const fm = mode === 'nfm' || mode === 'wfm' || mode === 'wfm_stereo';
  const audio = isAudioMode(mode);
  const filterMax = isIqMode(mode) ? iqViewWidth ?? preset.max : preset.max;

  function submit(event) {
    event.preventDefault();
    if (!active && canStart) void tune(settingsFromDraft(draft), audio);
  }

  return <form className="channel-form" onSubmit={submit} aria-label={label}>
    {!airband && <label>Frequency (MHz)<input name="frequency"
      type="number" min="70" max="6000" step="0.000001"
      required value={draft.frequency_text ?? draft.frequency_hz / 1e6}
      onChange={event => edit({frequency_text: event.target.value})} /></label>}
    <label>Demodulator<select value={mode} onChange={event => edit({mode: event.target.value, modeExplicit: true,
      filter_hz: MODES[event.target.value].width, filter_text: undefined}, 0)}>
      {Object.entries(MODES).map(([value, item]) => <option key={value} value={value}>{item.label}</option>)}
    </select></label>
    {airband ? <label>Passband<input readOnly
      value={`${AIRBAND_RANGE[0] / 1e6}–${AIRBAND_RANGE[1] / 1e6} MHz · ${preset.width / 1e6} MHz wide · AM`} /></label>
      : <label>Filter (kHz)<input name="filter"
      type="number" min={preset.min / 1000} max={filterMax / 1000}
      step="0.001" required readOnly={preset.min === preset.max} value={draft.filter_text ?? draft.filter_hz / 1000}
      onChange={event => edit({filter_text: event.target.value})} /></label>}
    {mode === 'dab' && <p>Tune to the exact DAB block centre (11A: 216.928 MHz).</p>}
    {audio && mode !== 'dab' && <label>Squelch (dBFS)<input name="squelch" type="number" min="-140" max="0" step="1" placeholder="Off"
      value={draft.squelch_dbfs ?? ''} onChange={event => edit({squelch_dbfs: event.target.value})} /></label>}
    {fm && <label>De-emphasis<select name="deemphasis" value={draft.deemphasis_us}
      onChange={event => edit({deemphasis_us: Number(event.target.value)}, 0)}>
      <option value="50">50 µs</option><option value="75">75 µs</option>
    </select></label>}
    {!active && <button type="submit" disabled={pending || !canStart}>
      {submitLabel ?? (airband ? 'Start Air Band Monitor' : mode === 'acars' ? 'Start ACARS decoding' : mode === 'pager' ? 'Start pager decoding'
        : mode === 'telemetry' ? 'Start telemetry decoding' : mode === 'vhf_qpsk' ? 'Start Orbit LN decoding'
          : BURST_FSK_MODES.includes(mode) ? 'Start burst decoding'
            : mode === 'dab' ? 'Start DAB' : isIqMode(mode) ? 'Start IQ stream' : 'Listen')}
    </button>}
  </form>;
}

function ExtraChannelAudio({channel}) {
  const player = useRef(null);
  const [status, setStatus] = useState(null);
  const [volume, setVolume] = useState(0.35);
  const playing = Boolean(status && status !== 'Could not start browser audio');
  useEffect(() => () => player.current?.close(), []);

  function toggle() {
    player.current?.close();
    player.current = null;
    if (playing) {
      setStatus(null);
      return;
    }
    try {
      player.current = createChannelAudio(volume, setStatus, `/api/listen/channels/${channel.id}/audio`);
      setStatus('Buffering audio…');
      void player.current.play();
    } catch {
      setStatus('Could not start browser audio');
    }
  }

  return <div className="channel-row-actions">
    <button type="button" onClick={toggle}>{playing ? 'Pause channel audio' : 'Play channel audio'}</button>
    {status && <span>{status}</span>}
    {playing && <label>Volume<input type="range" min="0" max="1" step="0.01" value={volume}
      onChange={event => {
        setVolume(event.target.valueAsNumber);
        player.current?.volume(event.target.valueAsNumber);
      }} /></label>}
  </div>;
}

function addedChannelOptions(settings, channel, receiver, band) {
  const {capture, state} = receiver;
  const airband = settings.mode === AIRBAND_MODE;
  const otherSettings = [state.settings, ...(state.additional_channels ?? []),
    ...(state.channels ?? []).filter(other => other.id !== channel?.id).map(other => other.settings)];
  const duplicate = (airband || settings.mode === 'vhf_qpsk') && otherSettings.some(other =>
    other?.mode === settings.mode && other.frequency_hz === settings.frequency_hz);
  const available = airband ? band?.available : settings.mode === 'dab' ? state.dab_available
    : settings.mode !== 'pager' || state.paging_available;
  const fits = airband || fitsCapture(settings, capture);
  const changed = !channel || channel.error || Object.keys(settings).some(key => settings[key] !== channel.settings[key]);
  return {airband, duplicate, available, fits, ready: changed && available && fits && validSettings(settings) && !duplicate};
}

function AddedChannelForm({channel, draft, edit, receiver, band, start}) {
  const {airband, duplicate, available, fits, ready} = addedChannelOptions(settingsFromDraft(draft), channel, receiver, band);
  return <>
    <ChannelForm draft={draft} edit={edit} pending={receiver.pending} active={Boolean(channel)}
      canStart={ready} tune={start} iqViewWidth={receiver.iqViewWidth}
      label={channel ? 'Edit channel' : 'New channel'} submitLabel="Start channel" />
    {duplicate && <p>This frequency and demodulator are already running.</p>}
    {!available && !duplicate && <p>{airband ? 'Air Band Monitor is unavailable.'
      : draft.mode === 'dab' ? 'Install SciPy and Numba on the receiver to enable DAB.' : 'Pager decoding is unavailable.'}</p>}
    {available && !fits && <p>The channel must fit in the current continuous IQ capture.</p>}
  </>;
}

function LiveChannelForm({channel, receiver, band, change}) {
  const [edit, setEdit] = useState(null);
  const {id, revision} = channel;
  const draft = edit?.revision === revision ? edit.draft : channel.settings;
  const settings = settingsFromDraft(draft);
  const {ready} = addedChannelOptions(settings, channel, receiver, band);

  const apply = useEffectEvent(async changeToApply => {
    const next = settingsFromDraft(changeToApply.draft);
    if (channel.revision !== changeToApply.revision || !addedChannelOptions(next, channel, receiver, band).ready) return;
    const result = await change(next, {id, revision: changeToApply.revision});
    setEdit(current => {
      if (!current || current.revision !== changeToApply.revision) return current;
      if (!result) return result === false && current === changeToApply ? {...current, failed: true} : current;
      if (current === changeToApply) return null;
      const updated = result.channels.find(item => item.id === id);
      return updated ? {...current, revision: updated.revision} : null;
    });
  });

  useEffect(() => {
    if (!ready || receiver.pending || !edit || edit.failed || edit.revision !== revision) return;
    const timer = setTimeout(() => void apply(edit), 250);
    return () => clearTimeout(timer);
  }, [edit, ready, receiver.pending, revision]);

  return <AddedChannelForm channel={channel} draft={draft}
    edit={fields => setEdit(current => ({revision,
      draft: {...(current?.revision === revision ? current.draft : channel.settings), ...fields}}))}
    receiver={receiver} band={band} />;
}

function IqStreamUrl({path, rate}) {
  const displayRate = rate >= 1e6 ? `${+(rate / 1e6).toFixed(3)} MS/s` : `${+(rate / 1000).toFixed(3)} kS/s`;
  return <label>IQ stream URL<input readOnly value={new URL(path, window.location.href).href}
    onFocus={event => event.target.select()} />{rate && <span>{displayRate} · complex float32</span>}</label>;
}

function AddedChannelPanel({channel, receiver, band, playback, demo, change, openOutput}) {
  const tune = channel.settings;
  const {capture, pending} = receiver;
  const status = channel.error || (!fitsCapture(tune, capture) ? 'Waiting for IQ capture'
    : channel.applied_revision !== channel.revision ? 'Starting…' : channel.squelched ? 'Squelched' : 'Running');
  const output = BURST_FSK_MODES.includes(tune.mode) ? 'burst_fsk'
    : {pager: 'pager', acars: 'acars', telemetry: 'telemetry'}[tune.mode];
  const stereo = tune.mode === 'wfm_stereo';
  const dab = tune.mode === 'dab';
  const stop = () => void change(null, channel);

  return <>
    <LiveChannelForm channel={channel} receiver={receiver} band={band} change={change} />
    {tune.mode === AIRBAND_MODE && band
      ? <AirBandMonitor state={band} demo={demo} active start={() => void change(tune, channel)} stop={stop}
        pending={pending} playback={playback} openOutput={openOutput} />
      : <div className={dab ? 'channel-output dab-card' : 'channel-output'} role={dab ? 'region' : undefined}
        aria-label={dab ? 'DAB channel information' : undefined}>
        {dab && <DabDetails key={channel.revision} channel={channel} />}
        <div role="status">{status}{!dab && Number.isFinite(channel.power_dbfs) && ` · ${channel.power_dbfs.toFixed(1)} dBFS`}</div>
        {dab && <ChannelMeasurements power={channel.power_dbfs} snr={channel.snr_db} />}
        {(stereo || tune.mode === 'wfm') && <BroadcastDetails stereo={stereo} broadcast={channel.broadcast} />}
        {isIqMode(tune.mode) && <IqStreamUrl path={`/api/listen/channels/${channel.id}/iq`} rate={channel.iq_rate_hz} />}
        {isAudioMode(tune.mode) && <ExtraChannelAudio key={tune.mode} channel={channel} />}
        <div className="channel-row-actions">
          <button type="button" disabled={pending} onClick={stop}>Stop channel</button>
          {output && <button type="button" onClick={() => openOutput(output)}>Open output</button>}
        </div>
      </div>}
  </>;
}

function ChannelMeasurements({power, snr}) {
  return <div className="channel-signal" role="group" aria-label="Channel measurements">
    <dl>
      <div><dt>Power</dt><dd>{Number.isFinite(power) ? `${power.toFixed(1)} dBFS` : '—'}</dd></div>
      <div><dt>Est. SNR</dt><dd>{Number.isFinite(snr) ? `${snr.toFixed(1)} dB` : '—'}</dd></div>
    </dl>
    <meter aria-label="Channel signal level" min="-140" max="0"
      value={Math.max(-140, Math.min(0, power ?? -140))} />
  </div>;
}

function PrimaryChannelPanel({receiver, start, stop, openOutput, band, playback, demo}) {
  const {active, state, capture, pending, error, audio, volume, changeVolume, play, pause, draft, edit, selection} = receiver;
  const airActive = state.settings?.mode === AIRBAND_MODE;
  const extraAir = state.channels?.find(channel => channel.settings.mode === AIRBAND_MODE);
  const airDraft = draft.mode === AIRBAND_MODE;
  const supportsAirChannel = Array.isArray(state.additional_channels);
  const ready = airDraft ? supportsAirChannel && Boolean(band?.available) && !extraAir
    : validSettings(selection) && fitsCapture(selection, capture);
  const iq = active && isIqMode(state.settings.mode);
  const acars = active && state.settings.mode === 'acars';
  const pager = active && state.settings.mode === 'pager';
  const telemetry = active && state.settings.mode === 'telemetry';
  const burstFsk = active && BURST_FSK_MODES.includes(state.settings.mode);
  const orbit = active && state.settings.mode === 'vhf_qpsk';
  const dab = active && state.settings.mode === 'dab';
  const pagingUnavailable = draft.mode === 'pager' && !state?.paging_available;
  const dabUnavailable = draft.mode === 'dab' && !state?.dab_available;
  const stereo = active && state.settings.mode === 'wfm_stereo';
  const broadcast = stereo || (active && state.settings.mode === 'wfm');
  const tuning = active && (pending || state.applied_revision !== state.revision);
  const power = tuning ? null : state?.power_dbfs;
  const snr = tuning ? null : state?.snr_db;
  const status = active && (!fitsCapture(state.settings, capture) ? 'Waiting for the selected channel in the IQ capture'
    : state.error ? 'Demodulation paused' : tuning ? 'Starting…' : iq ? 'Streaming IQ' : acars ? 'Decoding ACARS'
      : pager ? 'Decoding POCSAG / FLEX' : telemetry ? 'Decoding telemetry'
        : burstFsk ? 'Decoding FSK bursts'
          : orbit ? 'Decoding Orbit LN' : state.settings.mode === 'dab' ? 'DAB receiver running'
      : state.squelched ? 'Squelched' : audio || 'Audio paused');
  return <>
    <ChannelForm draft={draft} edit={edit} pending={pending} active={active}
      canStart={ready && !pagingUnavailable && !dabUnavailable} tune={start} iqViewWidth={receiver.iqViewWidth} />
    {airDraft && !supportsAirChannel && <p>Restart the receiver to enable the Air Band Monitor channel.</p>}
    {airDraft && extraAir && <p>Air Band Monitor is running in another channel.</p>}
    {(airDraft || airActive) && band && <AirBandMonitor state={band} demo={demo} active={airActive}
      start={() => void start(state.settings)} stop={stop}
      pending={pending} playback={playback} openOutput={openOutput} />}
    {pagingUnavailable && <p>Run <code>make paging-setup</code> and restart the receiver to enable POCSAG and FLEX.</p>}
    {dabUnavailable && <p>Install SciPy and Numba on the receiver and restart it to enable DAB.</p>}
    {!airDraft && (!capture
      ? <p>{state?.capture ? 'Waiting for the updated spectrum capture.' : 'Zoom in until the dashboard shows Continuous capture.'}</p>
      : !ready && <p>The entire channel must fit in the current IQ capture.</p>)}
    {active && !airActive && <div className={dab ? 'channel-output dab-card' : 'channel-output'}
      role={dab ? 'region' : undefined} aria-label={dab ? 'DAB channel information' : undefined}>
      {dab && <DabDetails key={state.revision} channel={state} />}
      <span role="status">{status}</span>
      <ChannelMeasurements power={power} snr={snr} />
      {broadcast && <BroadcastDetails stereo={stereo} broadcast={state.broadcast} />}
      {iq ? <IqStreamUrl path="/api/listen/iq" rate={state.iq_rate_hz} />
        : isAudioMode(state.settings.mode) && <>
        <label>Volume<input type="range" min="0" max="1" step="0.01" value={volume}
          onChange={event => changeVolume(event.target.valueAsNumber)} /></label>
        {audio && audio !== 'Could not start browser audio'
          ? <button type="button" onClick={pause}>Pause audio</button>
          : <button type="button" disabled={pending} onClick={play}>Play audio</button>}
      </>}
      <button type="button" disabled={pending} onClick={stop}>
        {acars ? 'Stop ACARS decoding' : pager ? 'Stop pager decoding' : telemetry ? 'Stop telemetry decoding'
          : burstFsk ? 'Stop burst decoding' : orbit ? 'Stop Orbit LN decoding' : iq ? 'Stop IQ stream' : 'Stop listening'}
      </button>
    </div>}
    {(acars || (!active && draft.mode === 'acars')) && <button className="open-receiver-output" type="button"
      onClick={() => openOutput('acars')}>Open ACARS output</button>}
    {(pager || (!active && draft.mode === 'pager')) && <button className="open-receiver-output" type="button"
      onClick={() => openOutput('pager')}>Open pager output</button>}
    {(telemetry || (!active && draft.mode === 'telemetry')) && <button className="open-receiver-output" type="button"
      onClick={() => openOutput('telemetry')}>Open telemetry output</button>}
    {(burstFsk || (!active && BURST_FSK_MODES.includes(draft.mode))) &&
      <button className="open-receiver-output" type="button" onClick={() => openOutput('burst_fsk')}>Open burst output</button>}
    {!error && !airActive && state.error && <p className="input-error" role="alert">{state.error}</p>}
  </>;
}

export function ChannelPanel({
  receiver, start, stop, changeExtra, closeTab, openOrbitPeer, close, openOutput, confirmSetting, band, playback, demo, visible,
}) {
  const {tabs, selectedTab, selectTab, state, pending, error} = receiver;
  const selected = tabs.find(tab => tab.id === selectedTab);
  const selectedChannel = selectedTab === PRIMARY_CHANNEL_TAB ? state : selected?.channel;
  const ramses = visible && selectedChannel?.settings?.mode === 'ramses' ? selectedChannel : null;
  const orbitChannels = [state, ...(state.channels ?? [])].filter(channel => channel.settings?.mode === 'vhf_qpsk');
  const orbitTunes = orbitChannels.map(channel => channel.settings);
  if (state.settings?.mode === 'vhf_qpsk') orbitTunes.push(...(state.additional_channels ?? []));
  // A missing IQ block clears applied revisions without changing the shared passband.
  const canStartCapture = !pending && orbitTunes.some(tune => fitsCapture(tune, receiver.capture));
  const orbitSelected = selectedTab === PRIMARY_CHANNEL_TAB
    ? receiver.draft.mode === 'vhf_qpsk' && (!receiver.active || state.settings.mode === 'vhf_qpsk')
    : selected.settings.mode === 'vhf_qpsk';
  const peer = orbitSelected && selected.running && state.orbit_peers?.find(hint =>
    hint.tuned_frequency_hz === selected.settings.frequency_hz);
  const capture = state.orbit_capture;

  async function add(settings) {
    const result = await changeExtra(settings);
    if (result) receiver.finishAdding(result.channels.at(-1));
  }

  return <SidebarPanel id="channel-panel" label="Channel controls" title="Channel"
    closeLabel="Close channel controls" close={close} actions={
      <button type="button" className="channel-add" onClick={receiver.addChannel} disabled={pending || !state.channels}
        title={state.channels ? undefined : 'Restart the receiver to add channels with different demodulators.'}>Add channel</button>
    }>
    <div className="channel-tabs">
      <SidebarTabs tabs={tabs.map(tab => ({...tab,
        closeAction: tab.running ? 'Stop and close' : tab.id === NEW_CHANNEL_TAB ? 'Discard' : null,
      }))} active={selectedTab} select={selectTab} label="Tuned channels"
        closeTab={closeTab} closeDisabled={pending} />
    </div>
    {tabs.map(tab => <SidebarTabPanel key={tab.id} id={tab.id} active={selectedTab}>
      <div className="channel-tab-content">
        {tab.id === PRIMARY_CHANNEL_TAB ? <PrimaryChannelPanel receiver={receiver} start={start} stop={stop}
          openOutput={openOutput} band={band} playback={playback} demo={demo} />
          : tab.id === NEW_CHANNEL_TAB ? <>
            <AddedChannelForm draft={receiver.newDraft} edit={receiver.editNew} receiver={receiver} band={band} start={add} />
            <button type="button" disabled={pending} onClick={() => receiver.finishAdding()}>Cancel</button>
          </> : <AddedChannelPanel channel={tab.channel} receiver={receiver} band={band} playback={playback}
            demo={demo} change={changeExtra} openOutput={openOutput} />}
      </div>
    </SidebarTabPanel>)}
    {ramses && <RamsesDeviceMap key={`${ramses.id ?? 'main'}-${ramses.settings.frequency_hz}-${ramses.settings.filter_hz}`}
      channelId={ramses.id} />}
    {peer && <OrbitPeer hint={peer} pending={pending} open={openOrbitPeer} />}
    {orbitSelected && orbitChannels.length > 0 && <OrbitChannels state={state} capture={receiver.capture}
      pending={pending} configure={receiver.setOrbitChannels} manage={state.channels == null || state.additional_channels?.length > 0} />}
    {orbitSelected && <OrbitCapture capture={capture} revision={state.revision} orbitGeneration={state.orbit_generation}
        carriers={state.orbit_activity}
        canStart={canStartCapture}
        confirm={confirmSetting} />}
    {error && <p className="input-error" role="alert">{error}</p>}
  </SidebarPanel>;
}
