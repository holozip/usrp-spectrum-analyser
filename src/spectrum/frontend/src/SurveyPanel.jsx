import {useEffect, useState} from 'react';
import {SidebarPanel} from './SidebarPanel.jsx';
import {fetchSurvey, fetchSurveyReport, writeSurvey} from './receiverApi.js';

const mhz = frequency => `${(frequency / 1e6).toFixed(6).replace(/0+$/, '').replace(/\.$/, '')} MHz`;
const labels = {pending: 'Queued', verified: 'Verified RF', mirror: 'Mirror', unresolved: 'Unresolved',
  duplicate: 'Repeat detection', overlap: 'Overlapping signal'};
const decoderNames = {wfm: 'Wide FM', wfm_stereo: 'FM stereo', dab: 'DAB', acars: 'ACARS', telemetry: 'VHF telemetry',
  zigbee_100k: 'Zigbee', fsk_4800: '4.8 kbaud FSK', fsk_2000: '2 kbaud FSK', ramses: 'RAMSES'};

export function SurveyPanel({close, disabled, openChannel}) {
  const [state, setState] = useState(null);
  const [report, setReport] = useState(null);
  const [low, setLow] = useState('70');
  const [high, setHigh] = useState('6000');
  const [save, setSave] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [cursor, setCursor] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    let timer;
    async function poll() {
      try {
        const [status, page] = await Promise.all([
          fetchSurvey(controller.signal), fetchSurveyReport(cursor, controller.signal),
        ]);
        if (!controller.signal.aborted) {
          setState(status);
          setReport(page);
        }
      } catch (reason) {
        if (!controller.signal.aborted) setError(reason.message);
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, 1200);
      }
    }
    poll();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [cursor]);

  async function command(action, values = {}) {
    setBusy(true);
    setError(null);
    try {
      const result = await writeSurvey({action, ...values});
      if (result.state) setState(result);
      if (action === 'start') setCursor(0);
      if (action === 'save') setReport(page => page && {...page,
        candidates: page.candidates.map(candidate => candidate.id === result.id ? result : candidate)});
    } catch (reason) {
      setError(reason.message);
    } finally {
      setBusy(false);
    }
  }

  async function listen(id) {
    setBusy(true);
    setError(null);
    try {
      await openChannel(id);
    } catch (reason) {
      setError(reason.message);
    } finally {
      setBusy(false);
    }
  }

  const running = state?.state === 'running';
  const paused = state?.state === 'paused';
  const counts = state?.counts;
  const candidates = report?.run?.id === state?.id ? report?.candidates : [];
  const validRange = low.trim() && high.trim() && Number(low) >= 70 && Number(high) <= 6000 && Number(low) < Number(high);
  const canStart = Boolean(state) && !running && !disabled && !busy && validRange;

  return <SidebarPanel id="survey-panel" label="Spectrum survey" title="Spectrum survey" closeLabel="Close survey" close={close}>
    {!running && <form className="survey-controls" onSubmit={event => {
      event.preventDefault();
      if (canStart) void command('start', {low_hz: Number(low) * 1e6, high_hz: Number(high) * 1e6, save_bookmarks: save});
    }}>
      <div className="survey-range">
        <label>From (MHz)<input type="number" min="70" max="6000" step="any" value={low}
          onChange={event => setLow(event.target.value)} /></label>
        <label>To (MHz)<input type="number" min="70" max="6000" step="any" value={high}
          onChange={event => setHigh(event.target.value)} /></label>
      </div>
      <label className="survey-save"><input type="checkbox" checked={save}
        onChange={event => setSave(event.target.checked)} /> Automatically bookmark verified signals</label>
      <div className="survey-actions">
        {paused && <button type="button" disabled={busy || disabled} onClick={() => void command('resume')}>Resume survey</button>}
        <button type="submit" disabled={!canStart}>{paused ? 'Start new survey' : 'Start survey'}</button>
      </div>
    </form>}
    {running && <button type="button" disabled={busy} onClick={() => void command('pause')}>Pause survey</button>}
    {disabled && !running && <p>Stop active channels and Air Band Monitor to start or resume a survey.</p>}
    {error && <p role="alert">{error}</p>}
    {state?.id && <div className="survey-progress">
      <p role="status">{running ? 'Running' : paused ? 'Paused' : 'Complete'} · {state.sampled_hops ?? 0}
        {state.total_hops == null ? '' : ` / ${state.total_hops}`} LO hops</p>
      {state.total_hops != null && <progress aria-label="Survey coverage" max={state.total_hops} value={state.sampled_hops} />}
      {state.target_hz != null && <p>Measuring {mhz(state.target_hz)}</p>}
      {state.reason && <p>{state.reason}</p>}
      <p>{counts?.verified ?? 0} verified · {counts?.mirror ?? 0} mirrors · {counts?.unresolved ?? 0} unresolved</p>
      {((counts?.duplicate ?? 0) + (counts?.overlap ?? 0)) > 0 &&
        <p>{counts?.duplicate ?? 0} repeats · {counts?.overlap ?? 0} overlaps</p>}
    </div>}
    {candidates?.length > 0 && <ol className="survey-candidates" aria-label="Survey candidates">
      {candidates.map(candidate => <li key={candidate.id}>
        <details>
          <summary>{mhz(candidate.result?.frequency_hz ?? candidate.peak.frequency_hz)} · {labels[candidate.status]}</summary>
          <p>{Math.round((candidate.result?.width_hz ?? candidate.peak.width_hz) / 100) / 10} kHz ·
            {' '}{candidate.peak.snr_db.toFixed(1)} dB peak SNR</p>
          {candidate.result?.parent_hz != null && <p>Parent {mhz(candidate.result.parent_hz)}</p>}
          {candidate.result?.duplicate_of && <p>Same RDS programme as candidate {candidate.result.duplicate_of}.</p>}
          {candidate.result?.overlaps && <p>Overlaps stronger FM candidate {candidate.result.overlaps}.</p>}
          {candidate.result?.demodulator && <p>{decoderNames[candidate.result.demodulator.mode]}
            {candidate.result.demodulator.rds_pi && ` · RDS ${candidate.result.demodulator.rds_pi}`}
            {candidate.result.demodulator.ensemble_id && ` · Ensemble ${candidate.result.demodulator.ensemble_id}`}
            {candidate.result.demodulator.valid_frames && ` · ${candidate.result.demodulator.valid_frames} valid frames`}</p>}
          {candidate.result?.observations?.length > 0 && <p>LO settings<br />
            {candidate.result.observations.map((leg, index) => <span className="survey-lo" key={index}>
              {mhz(leg.lo_hz)}{leg.overloaded ? ' · overload' : ''}</span>)}</p>}
          {candidate.status === 'verified' && <>
            {candidate.decoder_request && <p>{decoderNames[candidate.decoder_request.mode]} trial queued</p>}
            {candidate.decoder_trial && !candidate.decoder_trial.evidence &&
              <p>{decoderNames[candidate.decoder_trial.mode]} trial ended without a lock or validated frames.</p>}
            <div className="survey-actions">
              {!candidate.decoder_request && <label>Try demodulator <select value="" disabled={busy}
                onChange={event => void command('try_decoder', {candidate_id: candidate.id, mode: event.target.value})}>
                <option value="" disabled>Choose…</option>
                {Object.entries(decoderNames).filter(([mode]) => mode !== 'wfm').map(([mode, name]) =>
                  <option key={mode} value={mode}>{name}</option>)}
              </select></label>}
              {candidate.bookmark_id ? <button type="button" disabled={busy || running}
                onClick={() => void listen(candidate.bookmark_id)}>Open channel</button> :
                <button type="button" disabled={busy} onClick={() => void command('save', {candidate_id: candidate.id})}>Save bookmark</button>}
            </div>
          </>}
          {candidate.status === 'pending' && <button type="button" disabled={busy}
            onClick={() => void command('prioritize', {candidate_id: candidate.id})}>Analyze next</button>}
        </details>
      </li>)}
    </ol>}
    <div className="survey-actions">
      {cursor > 0 && <button type="button" onClick={() => setCursor(0)}>First results</button>}
      {report?.next_after != null && <button type="button" onClick={() => setCursor(report.next_after)}>More results</button>}
    </div>
  </SidebarPanel>;
}
