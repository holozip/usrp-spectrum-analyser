import {useState} from 'react';
import {clamp, LEFT_MARGIN, RIGHT_MARGIN} from './spectrumData.js';

const PIN_WIDTH = 28;
const PIN_GAP = 4;
const labelFor = hz => (hz / 1e6).toFixed(5) + ' MHz';

function nearbyGroups(markers, width) {
  const groups = [];
  for (const marker of markers) {
    const center = clamp(marker.x, PIN_WIDTH / 2, Math.max(PIN_WIDTH / 2, width - PIN_WIDTH / 2));
    const last = groups.at(-1);
    if (last && center - last.center < PIN_WIDTH + PIN_GAP) last.markers.push(marker);
    else groups.push({center, markers: [marker]});
  }
  return groups;
}

export function BandMonitorMarkers({layout, data, monitoring, timeline, active, playing, replay}) {
  const [expanded, setExpanded] = useState(null);
  const width = layout.width - LEFT_MARGIN - RIGHT_MARGIN;
  if (width < PIN_WIDTH || layout.height - layout.top <= 62) return null;

  const {low, high} = data;
  const inView = frequency => frequency >= low && frequency <= high;
  const x = frequency => (frequency - low) / (high - low) * width;
  const frequencies = new Map();
  if (monitoring) {
    for (const clip of timeline?.transmissions ?? []) {
      if (inView(clip.frequency_hz) && !frequencies.has(clip.frequency_hz)) {
        frequencies.set(clip.frequency_hz, {frequency: clip.frequency_hz, clip, recording: false});
      }
    }
    for (const frequency of active ?? []) {
      if (inView(frequency)) frequencies.set(frequency, {...frequencies.get(frequency), frequency, recording: true});
    }
  }

  const markers = [...frequencies.values()].sort((a, b) => a.frequency - b.frequency)
    .map(marker => ({...marker, x: x(marker.frequency)}));
  const groups = nearbyGroups(markers, width);
  const nowPlaying = playing && inView(playing.frequency_hz) ? x(playing.frequency_hz) : null;
  if (!groups.length && nowPlaying === null) return null;

  function listen(clip) {
    setExpanded(null);
    replay(clip);
  }

  return <div className="band-marker-layer" role="group" aria-label="Air Band Monitor frequency markers"
    style={{top: layout.top, left: LEFT_MARGIN, right: RIGHT_MARGIN}}
    onKeyDown={event => {
      if (event.key === 'Escape' && expanded !== null) {
        const pin = event.currentTarget.querySelector(`[data-group-frequency="${expanded}"]`);
        setExpanded(null);
        pin?.focus();
      }
    }}>
    {markers.map(marker => <span key={marker.frequency} className="band-frequency-line" aria-hidden="true"
      data-frequency-hz={marker.frequency} data-recording={marker.recording} style={{left: marker.x}} />)}
    {nowPlaying !== null && <>
      <span className="band-playing-line" aria-hidden="true" style={{left: nowPlaying}} />
      <span className="band-playing-label" role="status" data-frequency-hz={playing.frequency_hz}
        style={{left: clamp(nowPlaying, 38, Math.max(38, width - 38))}}
        title={labelFor(playing.frequency_hz)}>
        <span className="visually-hidden">{labelFor(playing.frequency_hz)} </span>Playing
      </span>
    </>}
    {groups.map(({center, markers: group}) => {
      const [first] = group;
      const grouped = group.length > 1;
      const recording = group.some(marker => marker.recording);
      const open = grouped && expanded === first.frequency;
      const title = grouped ? `${group.length} monitored frequencies` : first.clip
        ? 'Replay latest clip at ' + labelFor(first.frequency) : 'Recording at ' + labelFor(first.frequency);
      return <div key={first.frequency}>
        <button type="button" className="band-frequency-pin" data-group-frequency={first.frequency}
          data-recording={recording} aria-label={title} aria-expanded={grouped ? open : undefined}
          aria-description={recording && (grouped || first.clip) ? 'Recording now' : undefined}
          title={title} disabled={!grouped && !first.clip} style={{left: center}}
          onClick={() => grouped ? setExpanded(open ? null : first.frequency) : listen(first.clip)}>
          {grouped ? group.length : <span className={first.clip ? 'band-pin-play' : 'band-pin-record'} aria-hidden="true" />}
        </button>
        {open && <div className="band-pin-list" role="group" aria-label="Nearby monitored frequencies"
          style={{left: clamp(center, Math.min(114, width / 2), Math.max(width / 2, width - 114))}}>
          {group.map(marker => <button type="button" key={marker.frequency} disabled={!marker.clip}
            aria-label={(marker.clip ? 'Replay latest clip at ' : 'Recording at ') + labelFor(marker.frequency)}
            onClick={() => listen(marker.clip)}>
            {labelFor(marker.frequency)}
            {marker.recording && <span>Recording</span>}
          </button>)}
        </div>}
      </div>;
    })}
  </div>;
}
