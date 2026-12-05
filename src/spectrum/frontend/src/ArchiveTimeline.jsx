import {useRef, useState} from 'react';
import {useChartWheel, verticalWheelPixels} from './chartEvents.js';
import {clamp} from './spectrumData.js';
import {ArchiveActivity} from './ArchiveActivity.jsx';

const MINUTE = 60_000;
const SCALES = [[1440, '24 hours'], [720, '12 hours'], [60, '1 hour'], [10, '10 minutes'], [1, '1 minute']];
const localTime = new Intl.DateTimeFormat(undefined, {dateStyle: 'short', timeStyle: 'medium'});

export function ArchiveTimeline({bounds, time, seek, step, loading, error, shown, close, activityLow, activityHigh}) {
  const [scale, setScale] = useState(1440);
  const [centre, setCentre] = useState(null);
  const slider = useRef(null);
  const duration = scale * MINUTE;
  const start = clamp((centre ?? time) - duration / 2, bounds.first, Math.max(bounds.first, bounds.last - duration));
  const end = Math.min(bounds.last, start + duration);
  const status = error ? 'Archive read failed' : loading ? 'Loading archive…' : localTime.format(shown ?? time);

  function jump(timestamp) {
    const next = clamp(timestamp, bounds.first, bounds.last);
    setCentre(next);
    seek(next);
  }

  useChartWheel(slider, event => {
    const delta = verticalWheelPixels(event);
    if (!delta || Math.abs(event.deltaX) > Math.abs(event.deltaY)) return;
    event.preventDefault();
    if (event.ctrlKey) {
      const index = SCALES.findIndex(([minutes]) => minutes === scale);
      setScale(SCALES[clamp(index - Math.sign(delta), 0, SCALES.length - 1)][0]);
      setCentre(time);
    } else {
      jump(time + Math.sign(delta) * duration / 20);
    }
  });

  function keys(event) {
    if (event.key === 'PageUp' || event.key === 'PageDown') {
      jump(time + (event.key === 'PageUp' ? 1 : -1) * duration);
    } else if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      step(event.key === 'ArrowLeft' ? -1 : 1);
    } else {
      return;
    }
    event.preventDefault();
  }

  return <div className="display-history archive-timeline" role="group" aria-label="Receiver archive controls">
    <button type="button" onClick={close}>Go live</button>
    <select aria-label="Archive time scale" value={scale} onChange={event => {
      setCentre(time);
      setScale(Number(event.currentTarget.value));
    }}>
      {SCALES.map(([minutes, label]) => <option key={minutes} value={minutes}>{label}</option>)}
    </select>
    <input ref={slider} type="range" aria-label="Archive time" min={Math.floor(start)} max={Math.floor(end)}
      value={clamp(time, start, end)} aria-valuetext={status}
      title="Drag to seek. Use arrow keys for sweeps, Page Up or Down to jump a window, or Ctrl-scroll to zoom time."
      onKeyDown={keys} onChange={event => seek(event.currentTarget.valueAsNumber)} />
    <label className="archive-jump">Jump to time <input type="datetime-local" aria-label="Jump to archive time"
      onChange={event => {
        const timestamp = new Date(event.currentTarget.value).getTime();
        if (Number.isFinite(timestamp)) jump(timestamp);
      }} /></label>
    <output>{status}</output>
    <ArchiveActivity low={activityLow} high={activityHigh} time={time} bounds={bounds} jump={jump} />
  </div>;
}
