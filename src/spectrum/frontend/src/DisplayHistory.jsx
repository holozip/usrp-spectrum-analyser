import {useRef} from 'react';
import {useChartWheel, verticalWheelPixels} from './chartEvents.js';

const clock = new Intl.DateTimeFormat(undefined, {hour: 'numeric', minute: '2-digit', second: '2-digit'});

function duration(milliseconds) {
  const seconds = Math.floor(milliseconds / 1000);
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

export function DisplayHistory({history, frozen, openArchive}) {
  const {oldest, newest, selected, seekTime, step, loading, memoryOnly} = history;
  const slider = useRef(null);
  const available = Boolean(oldest && newest !== oldest);
  const status = frozen ? `${loading ? 'Loading' : 'Paused'} · ${clock.format(selected.time)}`
    : `Live · ${duration(newest ? newest.elapsed - oldest.elapsed : 0)} ${memoryOnly ? 'in RAM' : 'buffered'}`;

  useChartWheel(slider, event => {
    const delta = verticalWheelPixels(event);
    if (!available || event.ctrlKey || Math.abs(event.deltaX) > Math.abs(event.deltaY) || !delta) return;
    event.preventDefault();
    step(-Math.sign(delta) * Math.max(1, Math.round(Math.abs(delta) / 24)));
  });

  function handleKeyDown(event) {
    const offset = {ArrowLeft: -1, ArrowDown: -1, ArrowRight: 1, ArrowUp: 1}[event.key];
    if (!offset) return;
    event.preventDefault();
    step(offset);
  }

  return <div className="display-history" role="group" aria-label="Display history controls">
    <label htmlFor="display-history">Display history</label>
    <input id="display-history" ref={slider} type="range" disabled={!available}
      min={oldest?.elapsed ?? 0} max={newest?.elapsed ?? 0} value={selected?.elapsed ?? 0}
      aria-valuetext={status} title="Drag or scroll to review both plots. Arrow keys step through captures."
      onChange={event => seekTime(event.currentTarget.valueAsNumber)} onKeyDown={handleKeyDown} />
    <output htmlFor="display-history" aria-live="off" title={frozen ? new Date(selected.time).toLocaleString() : undefined}>
      {status}
    </output>
    {openArchive && <button type="button" onClick={openArchive}>Browse archive</button>}
  </div>;
}
