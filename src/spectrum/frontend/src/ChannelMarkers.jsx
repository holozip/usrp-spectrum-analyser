import {useRef, useState} from 'react';
import {channelTitle, snapFrequency} from './channelSettings.js';
import {AIRBAND_MODE, channelEdges, clamp, frequencyLabel} from './spectrumData.js';

const ROW_HEIGHT = 30;
const MARKER_HEIGHT = 26;
const EDGE_SIZE = 20;

function widthAtEdge(settings, edge, frequency, limits) {
  const distance = edge === 0 ? settings.frequency_hz - frequency : frequency - settings.frequency_hz;
  return snapFrequency(distance * (settings.mode === 'usb' || settings.mode === 'lsb' ? 1 : 2), limits);
}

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
  const {markers, selectedTab, pending, selectTab, tuneMarker, resizeMarker} = channel;
  const showLabels = surface !== 'Waterfall';
  const toX = frequency => (frequency - low) * width / (high - low);
  const presented = markers.map(marker => {
    const frequency = marker.id === preview?.id && preview.edge == null ? preview.value : marker.settings.frequency_hz;
    const title = channelTitle({...marker.settings, frequency_hz: frequency});
    const label = marker.settings.mode === AIRBAND_MODE ? title : title.replace(' MHz', '');
    return {...marker, frequency, title, label};
  });
  const positions = markerPositions(presented, preview?.id ?? selectedTab, low, high, width, showLabels);
  if (!positions.size) return null;
  const lastLabelRow = Math.max(0, ...[...positions.values()].map(({row}) => row)
    .filter(row => row * ROW_HEIGHT + MARKER_HEIGHT <= height));
  const gripTop = clamp((lastLabelRow + 1) * ROW_HEIGHT, 0, height - 2 * EDGE_SIZE - 2);

  function start(event, marker, edge = null) {
    const bounds = edge == null ? marker.limits : marker.filterLimits;
    if (!event.isPrimary || event.button !== 0 || !bounds || pending || drag.current) return;
    const limits = edge == null ? {...bounds,
      min: Math.max(bounds.min, Math.ceil(low)), max: Math.min(bounds.max, Math.floor(high))} : bounds;
    if (limits.min > limits.max) return;
    const frequency = edge == null ? marker.frequency : channelEdges(marker.settings)[edge];
    drag.current = {id: marker.id, pointer: event.pointerId, origin: event.clientX, limits, edge, settings: marker.settings,
      hzPerPixel: (high - low) / layer.current.getBoundingClientRect().width, frequency, low, high};
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function move(event) {
    const current = drag.current;
    if (current?.pointer !== event.pointerId) return;
    const dx = event.clientX - current.origin;
    if (current.target == null && Math.abs(dx) < 3) return;
    const frequency = current.frequency + dx * current.hzPerPixel;
    current.target = current.edge == null ? snapFrequency(frequency, current.limits)
      : widthAtEdge(current.settings, current.edge, clamp(frequency, current.low, current.high), current.limits);
    setPreview({id: current.id, edge: current.edge, value: current.target});
  }

  async function end(event) {
    const current = drag.current;
    if (current?.pointer !== event.pointerId) return;
    drag.current = null;
    if (current.target == null) return;
    selectTab(current.id);
    try {
      if (current.edge == null) await tuneMarker(current.id, current.target);
      else await resizeMarker(current.id, current.target, current.settings);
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

  function nudgeEdge(event, marker, edge, frequency, [min, max]) {
    if (pending || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const direction = event.key === 'ArrowLeft' ? -1 : 1;
    const step = marker.limits?.step ?? 100;
    const next = event.key === 'Home' ? min : event.key === 'End' ? max
      : clamp(frequency + direction * step * (event.shiftKey ? 10 : 1), min, max);
    void resizeMarker(marker.id, widthAtEdge(marker.settings, edge, next, marker.filterLimits), marker.settings);
  }

  return <div className="channel-markers" data-surface={surface} ref={layer} style={style}
    role="group" aria-label={`${surface} channel markers`}>
    {presented.map(marker => {
      const position = positions.get(marker.id);
      if (!position) return null;
      const {x, buttonX, row, buttonWidth} = position;
      const selected = marker.id === selectedTab;
      const action = marker.limits ? 'Tune' : 'Select';
      const resizing = marker.id === preview?.id && preview.edge != null;
      const edges = selected && showLabels && marker.filterLimits ? channelEdges(resizing
        ? {...marker.settings, filter_hz: preview.value} : marker.settings) : [];
      const grips = edges.map((frequency, edge) => clamp(toX(frequency) - (edge === 0 ? EDGE_SIZE : 0),
        0, Math.max(0, width - EDGE_SIZE)));
      return <div key={marker.id} className="channel-marker" data-channel={marker.id} data-selected={selected}
        style={{'--channel-color': marker.color, '--marker-x': `${x}px`}}>
        <span className="channel-marker-line" aria-hidden="true" />
        {resizing && edges.length > 0 && <span className="channel-resize-preview" aria-hidden="true"
          style={{left: toX(edges[0]), width: toX(edges[1]) - toX(edges[0])}} />}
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
        {edges.map((frequency, edge) => {
          if (frequency === marker.frequency || (!resizing && (frequency < low || frequency > high))) return null;
          const {min, max} = marker.filterLimits;
          const near = channelEdges({...marker.settings, filter_hz: min})[edge];
          const far = channelEdges({...marker.settings, filter_hz: max})[edge];
          const bounds = edge === 0 ? [far, near] : [near, far];
          const top = gripTop + (edge === 1 && grips[1] - grips[0] < EDGE_SIZE ? EDGE_SIZE + 2 : 0);
          const title = `${marker.title} ${edge === 0 ? 'lower' : 'upper'} filter edge`;
          return <button key={edge} type="button" role="slider" className="channel-filter-edge"
            aria-label={title} aria-valuemin={Math.min(bounds[0], frequency)} aria-valuemax={Math.max(bounds[1], frequency)}
            aria-valuenow={frequency}
            aria-valuetext={frequencyLabel(frequency, true)} aria-disabled={pending}
            title={`${title} · Drag to resize, or use Left and Right`}
            style={{top, left: grips[edge], width: EDGE_SIZE, height: EDGE_SIZE,
              '--filter-edge': `${toX(frequency) - grips[edge]}px`}}
            onPointerDown={event => start(event, marker, edge)} onPointerMove={move} onPointerUp={end}
            onPointerCancel={cancel} onLostPointerCapture={cancel}
            onKeyDown={event => nudgeEdge(event, marker, edge, frequency, bounds)} />;
        })}
      </div>;
    })}
  </div>;
}
