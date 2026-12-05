import {useEffect, useLayoutEffect, useMemo, useRef, useState} from 'react';
import {fetchArchiveActivity} from './receiverApi.js';

const MINUTE = 60_000;
const DAY = 24 * 60 * MINUTE;
const timeLabel = new Intl.DateTimeFormat(undefined, {dateStyle: 'short', timeStyle: 'medium'});
const noPoints = [];

export function ArchiveActivity({low, high, time, bounds, jump}) {
  const canvas = useRef(null);
  const [size, setSize] = useState({width: 1, height: 1});
  const [loaded, setLoaded] = useState(null);
  const [hover, setHover] = useState(null);
  const end = (Math.floor(bounds.last / MINUTE) + 1) * MINUTE;
  const start = end - DAY;
  const key = `${low}/${high}`;
  const activity = loaded?.key === key ? loaded.activity : null;
  const error = loaded?.key === key && loaded.error;

  useEffect(() => {
    const controller = new AbortController();
    const {signal} = controller;
    let timer;
    async function request() {
      let activity;
      try {
        activity = await fetchArchiveActivity(low, high, signal);
        if (!signal.aborted) setLoaded({key, activity});
      } catch {
        if (!signal.aborted) setLoaded(current => current?.key === key && current.activity
          ? {...current, error: true} : {key, error: true});
      }
      if (!signal.aborted) timer = setTimeout(request, activity?.pending ? 8000 : 30_000);
    }
    timer = setTimeout(request, 220);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [low, high, key]);

  useLayoutEffect(() => {
    const graph = canvas.current;
    function resize() {
      const {width, height} = graph.getBoundingClientRect();
      const ratio = window.devicePixelRatio;
      const next = {width: Math.max(1, Math.round(width * ratio)), height: Math.max(1, Math.round(height * ratio))};
      setSize(previous => previous.width === next.width && previous.height === next.height ? previous : next);
    }
    const observer = new ResizeObserver(resize);
    observer.observe(graph);
    resize();
    return () => observer.disconnect();
  }, []);

  const points = activity?.points ?? noPoints;
  useLayoutEffect(() => {
    const context = canvas.current.getContext('2d');
    const {width, height} = size;
    context.clearRect(0, 0, width, height);
    const strongest = Math.max(12, ...points.map(([, rise]) => rise));
    for (const [minute, rise] of points) {
      const left = Math.floor(width * (minute - start) / DAY);
      const right = Math.ceil(width * (minute + MINUTE - start) / DAY);
      const bar = Math.max(1, Math.round(height * rise / strongest));
      context.fillStyle = rise >= strongest * .75 ? '#f1be61' : rise ? '#66dec5' : '#426661';
      context.fillRect(left, height - bar, right - left, bar);
    }
  }, [points, size, start]);

  const peaks = useMemo(() => points.filter(([, rise]) => rise > 0), [points]);
  const candidate = hover == null ? null : pick(hover);
  const status = candidate ? `+${candidate[1]} dB · ${timeLabel.format(candidate[2])}`
    : error ? 'Activity unavailable' : !activity ? 'Loading activity…'
      : activity.pending ? `${activity.pending} min still indexing` : 'Power rise between sweeps';

  function pick(offset) {
    const timestamp = start + offset * DAY;
    const target = Math.floor(timestamp / MINUTE) * MINUTE;
    let distance = Math.max(MINUTE / 2, DAY * 3 / size.width);
    let result = null;
    for (const point of peaks) {
      if (point[0] === target) return point;
      const delta = Math.abs(point[0] + MINUTE / 2 - timestamp);
      if (delta > distance) continue;
      if (delta < distance || !result || point[1] > result[1]) {
        result = point;
        distance = delta;
      }
    }
    return result;
  }

  function position(event) {
    const rect = event.currentTarget.getBoundingClientRect();
    return (event.clientX - rect.left) / rect.width;
  }

  function handleKey(event) {
    const point = event.key === 'ArrowLeft' ? peaks.findLast(([, , at]) => at < time)
      : event.key === 'ArrowRight' ? peaks.find(([, , at]) => at > time)
        : event.key === 'Home' ? peaks[0] : event.key === 'End' ? peaks.at(-1) : null;
    if (!point) return;
    event.preventDefault();
    setHover(null);
    jump(point[2]);
  }

  return <div className="archive-activity">
    <span>24-hour activity</span>
    <div className="archive-activity-graph">
      <canvas ref={canvas} width={size.width} height={size.height} tabIndex={0} role="slider"
        aria-label="Archive activity" aria-valuemin={start} aria-valuemax={end} aria-valuenow={time}
        aria-valuetext={timeLabel.format(time)} title="Click a peak or use Left and Right to jump between peaks."
        onPointerMove={event => setHover(position(event))} onPointerLeave={() => setHover(null)}
        onClick={event => {
          const point = pick(position(event));
          if (point) jump(point[2]);
        }} onKeyDown={handleKey} />
      {time >= start && time <= end && <span className="archive-activity-position" aria-hidden="true"
        style={{left: `${100 * (time - start) / DAY}%`}} />}
    </div>
    <output aria-live="off">{status}</output>
  </div>;
}
