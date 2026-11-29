import {useState} from 'react';
import {SidebarPanel} from './SidebarPanel.jsx';
import {AIRBAND_TITLE} from './spectrumData.js';

const clipTime = new Intl.DateTimeFormat(undefined, {
  hour: '2-digit', minute: '2-digit', second: '2-digit', fractionalSecondDigits: 1,
});

const transcriptStatus = {
  pending: 'Transcribing…',
  no_speech: 'No confident transcript',
  unclear: 'Possible speech, words unclear',
  uncertain: 'Low-confidence transcript',
  failed: 'Transcript unavailable',
};

export function BandMonitorPanel({state, demo, configure, close, open, playback}) {
  const [commandError, setCommandError] = useState(null);
  const [pending, setPending] = useState(false);
  const [clearing, setClearing] = useState(false);
  const {timeline, loadError, player, selected, audioError, autoplay, queued, replay, toggleAutoplay,
    clearTimeline, events} = playback;
  const transmissions = timeline?.transmissions;

  async function toggle() {
    setPending(true);
    setCommandError(null);
    try {
      await configure(!state.enabled);
    } catch (failure) {
      setCommandError(failure.message);
    } finally {
      setPending(false);
    }
  }

  async function clear() {
    if (!window.confirm('Clear all Band Monitor clips and transcripts?')) return;
    setClearing(true);
    setCommandError(null);
    try {
      await clearTimeline();
    } catch {
      setCommandError('Could not clear the timeline. Try again.');
    } finally {
      setClearing(false);
    }
  }

  const status = state.error || (!state.available ? 'Requires SciPy and the default receiver rate.'
    : !state.enabled ? 'Stopped' : !state.receiving ? 'Waiting for continuous capture…'
      : state.calibrating ? 'Calibrating noise floor…'
      : demo ? 'Monitoring simulated airband' : 'Monitoring airband');
  const [low, high] = state.range_hz;

  return <SidebarPanel id="band-monitor-panel" label="Band Monitor" title="Band Monitor"
    closeLabel="Close Band Monitor" close={close} hidden={!open}>
    <div className="band-monitor-controls">
      <div>
        <strong>{AIRBAND_TITLE}</strong>
        <p>{low / 1e6}–{high / 1e6} MHz · AM</p>
      </div>
      <button type="button" onClick={toggle} disabled={pending || !state.available}>
        {state.enabled ? 'Stop' : 'Start'}
      </button>
    </div>
    <p role="status" className="band-monitor-status" data-receiving={state.receiving}>
      {status}{state.enabled && state.gaps > 0 ? ' · Capture gaps ' + state.gaps : ''}
    </p>
    {commandError && <p role="alert">{commandError}</p>}
    <div className="band-timeline" role="region" aria-label="Transmission timeline">
      <div className="band-timeline-heading">
        <h3>Transmissions</h3>
        <div className="band-timeline-actions">
          <button type="button" disabled={!timeline} aria-pressed={autoplay} onClick={toggleAutoplay}
            title="Play new clips as they finish">Autoplay</button>
          {state.clear_available && <button type="button" disabled={!transmissions?.length || clearing}
            onClick={clear}>Clear timeline</button>}
        </div>
      </div>
      {autoplay && <p className="band-autoplay-status">{queued > 0 ? `${queued} queued` : 'Autoplaying new clips'}</p>}
      <audio ref={player} controls preload="none" hidden={!selected} aria-label="Recorded transmission" {...events} />
      {audioError && <p role="alert">{audioError}</p>}
      {loadError && <p role="status">Could not load the timeline. Retrying…</p>}
      {!loadError && transmissions?.length === 0 && <p>No transmissions recorded yet.</p>}
      {state.transcription_available === false && <p>Local transcription is unavailable.</p>}
      {Boolean(transmissions?.length) && <ol aria-label="Recorded transmissions">
        {transmissions.map(clip => {
          const frequency = (clip.frequency_hz / 1e6).toFixed(5) + ' MHz';
          const date = new Date(clip.started_at);
          return <li key={clip.id} data-selected={selected?.id === clip.id}>
            <div>
              <strong>{frequency}</strong>
              <p>Channel {(clip.channel_hz / 1e6).toFixed(3)}</p>
            </div>
            <div className="band-timeline-details">
              <time dateTime={clip.started_at} title={date.toLocaleString()}>{clipTime.format(date)}</time>
              <span>{clip.duration_seconds.toFixed(1)} s{clip.incomplete ? ' · Interrupted' : ''}</span>
            </div>
            <button type="button" onClick={() => replay(clip)} aria-label={'Listen to ' + frequency}>Listen</button>
            {clip.transcript && <p className="band-transcript" aria-label="Machine transcript">{clip.transcript}</p>}
            {transcriptStatus[clip.transcript_status] && <p className="band-transcript-status">
              {transcriptStatus[clip.transcript_status]}
            </p>}
          </li>;
        })}
      </ol>}
    </div>
  </SidebarPanel>;
}
