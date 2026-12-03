import {useRef, useState} from 'react';
import {channelTitle, snapFrequency} from './channelSettings.js';
import {AIRBAND_MODE, clamp} from './spectrumData.js';

const ROW_HEIGHT = 30;
const MARKER_HEIGHT = 26;

function markerPositions(markers, selectedTab, low, high, width, showLabels) {
  const positions = new Map();
  const rows = [];
  const visible = markers.filter(marker => marker.frequency >= low && marker.frequency <= high);
  // Give the selected marker the first row when several carriers overlap.
  const ordered = [...visible].sort((a, b) => Number(b.id === selectedTab) - Number(a.id === selectedTab)
    || a.frequency - b.frequency);
  for (const marker of ordered) {
    const buttonWidth = Math.min(width, showLabels ? clamp(marker.label.length * 6 + 12, 55, 124) : MARKER_HEIGHT);
    const x = (marker.frequency - low) * width / (high - low);
    const buttonX = clamp(x, buttonWidth / 2, width - buttonWidth / 2);
    const left = buttonX - buttonWidth / 2;
    const right = buttonX + buttonWidth / 2;
    let row = rows.findIndex(intervals => intervals.every(([start, end]) => right + 4 <= start || left >= end + 4));
    if (row < 0) {
      row = rows.length;
      rows.push([]);
    }
    rows[row].push([left, right]);
    positions.set(marker.id, {x, buttonX, row, buttonWidth});
  }
  return positions;
}

export function ChannelMarkers({channel, data, width, height, style, surface}) {
  const layer = useRef(null);
  const drag = useRef(null);
  const [preview, setPreview] = useState(null);
  const low = data.low;
  const high = data.high;
  if (!channel || !(width > 0) || !(height > 0) || !(high > low)) return null;
  const {markers, selectedTab, pending, selectTab, tuneMarker} = channel;
  const showLabels = surface !== 'Waterfall';
  const presented = markers.map(marker => {
    const frequency = marker.id === preview?.id ? preview.frequency : marker.settings.frequency_hz;
    const title = channelTitle({...marker.settings, frequency_hz: frequency});
    const label = marker.settings.mode === AIRBAND_MODE ? title : title.replace(' MHz', '');
    return {...marker, frequency, title, label};
  });
  const positions = markerPositions(presented, preview?.id ?? selectedTab, low, high, width, showLabels);
  if (!positions.size) return null;

  function start(event, marker) {
    if (!event.isPrimary || event.button !== 0 || !marker.limits || pending) return;
    const limits = {...marker.limits,
      min: Math.max(marker.limits.min, Math.ceil(low)), max: Math.min(marker.limits.max, Math.floor(high))};
    if (limits.min > limits.max) return;
    drag.current = {id: marker.id, pointer: event.pointerId, origin: event.clientX, limits,
      hzPerPixel: (high - low) / layer.current.getBoundingClientRect().width, frequency: marker.frequency};
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function move(event) {
    const current = drag.current;
    if (current?.pointer !== event.pointerId) return;
    const dx = event.clientX - current.origin;
    if (current.target == null && Math.abs(dx) < 3) return;
    current.target = snapFrequency(current.frequency + dx * current.hzPerPixel, current.limits);
    setPreview({id: current.id, frequency: current.target});
  }

  async function end(event) {
    const current = drag.current;
    if (current?.pointer !== event.pointerId) return;
    drag.current = null;
    if (current.target == null) return;
    selectTab(current.id);
    try {
      await tuneMarker(current.id, current.target);
    } finally {
      setPreview(value => value?.id === current.id ? null : value);
    }
  }

  function cancel(event) {
    if (drag.current?.pointer !== event.pointerId) return;
    drag.current = null;
    setPreview(null);
  }

  function nudge(event, marker) {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    if (!marker.limits || pending) return;
    event.preventDefault();
    const direction = event.key === 'ArrowLeft' ? -1 : 1;
    selectTab(marker.id);
    void tuneMarker(marker.id, marker.frequency + direction * marker.limits.step * (event.shiftKey ? 10 : 1));
  }

  return <div className="channel-markers" data-surface={surface} ref={layer} style={style}
    role="group" aria-label={`${surface} channel markers`}>
    {presented.map(marker => {
      const position = positions.get(marker.id);
      if (!position) return null;
      const {x, buttonX, row, buttonWidth} = position;
      const selected = marker.id === selectedTab;
      const action = marker.limits ? 'Tune' : 'Select';
      return <div key={marker.id} className="channel-marker" data-channel={marker.id} data-selected={selected}
        style={{'--channel-color': marker.color, '--marker-x': `${x}px`}}>
        <span className="channel-marker-line" aria-hidden="true" />
        {row * ROW_HEIGHT + MARKER_HEIGHT <= height && <button type="button" className="channel-marker-handle"
          data-tunable={Boolean(marker.limits)} aria-label={`${action} ${marker.title}`} aria-pressed={selected}
          title={marker.limits ? `${marker.title} · Drag to tune, or use Left and Right` : marker.title}
          style={{left: buttonX, top: row * ROW_HEIGHT, width: buttonWidth}}
          onClick={() => selectTab(marker.id)}
          onPointerDown={event => start(event, marker)} onPointerMove={move} onPointerUp={end}
          onPointerCancel={cancel} onLostPointerCapture={cancel}
          onKeyDown={event => nudge(event, marker)}>
          {showLabels && marker.label}
        </button>}
      </div>;
    })}
  </div>;
}
