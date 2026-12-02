import {useState} from 'react';
import {AIRBAND_TITLE} from './spectrumData.js';

export function AirBandMonitor({state, demo, active, start, stop, pending, playback, openOutput}) {
  const [commandError, setCommandError] = useState(null);
  const [clearing, setClearing] = useState(false);
  const {timeline, loadError, autoplay, queued, toggleAutoplay, clearTimeline} = playback;
  const transmissions = timeline?.transmissions;

  async function clear() {
    if (!window.confirm('Clear all Air Band Monitor clips and transcripts?')) return;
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

  return <section aria-label={AIRBAND_TITLE} className="channel-output">
    <p role="status" className="band-monitor-status" data-receiving={state.receiving}>
      {status}{state.enabled && state.gaps > 0 ? ' · Capture gaps ' + state.gaps : ''}
    </p>
    {active && <div className="band-timeline-actions">
      {state.error && <button type="button" disabled={pending} onClick={start}>Retry Air Band Monitor</button>}
      <button type="button" disabled={pending} onClick={stop}>Stop Air Band Monitor</button>
    </div>}
    {commandError && <p role="alert">{commandError}</p>}
    <div className="band-timeline" role="region" aria-label="Recordings">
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
      {loadError && <p role="status">Could not load the timeline. Retrying…</p>}
      {!loadError && transmissions?.length === 0 && <p>No transmissions recorded yet.</p>}
      {state.transcription_available === false && <p>Local transcription is unavailable.</p>}
      {Boolean(transmissions?.length) && <p>{transmissions.length} {transmissions.length === 1 ? 'recording' : 'recordings'}</p>}
      <button className="open-receiver-output" type="button" onClick={() => openOutput('airband')}>Open airband output</button>
    </div>
  </section>;
}
