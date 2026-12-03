import {useState} from 'react';
import {writeDabStation} from './receiverApi.js';

function NowPlaying({details, artwork, station, channelId}) {
  const {title, artist, text} = details ?? {};
  const endpoint = channelId == null ? '/api/listen' : `/api/listen/channels/${channelId}`;
  return <section className="dab-now-playing" aria-label="Now Playing" data-has-logo={Boolean(artwork)}>
    {artwork && <img className="dab-station-logo" src={`${endpoint}/dab-logo/${artwork.id}`}
      alt={`${station} broadcast logo`} width={artwork.width} height={artwork.height} />}
    <div className="dab-now-playing-text">
      <h3>Now Playing</h3>
      <div aria-live="polite">
        {title || artist ? <>
          {title && <strong>{title}</strong>}
          {artist && <p>{artist}</p>}
        </> : <p>{text || 'Waiting for broadcast text…'}</p>}
      </div>
    </div>
  </section>;
}

export function DabDetails({channel}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState(null);
  const dab = channel.dab;
  const station = dab?.stations.find(item => item.id === dab.selected);
  const ensemble = dab?.ensemble || (dab?.ensemble_id != null
    ? `Ensemble ${dab.ensemble_id.toString(16).toUpperCase()}` : 'DAB ensemble');

  async function select(event) {
    setPending(true);
    setError(null);
    try {
      await writeDabStation(event.target.value || null, channel.revision, channel.id);
    } catch (failure) {
      setError(failure.message);
    } finally {
      setPending(false);
    }
  }

  return <div className="dab-details">
    <header className="dab-card-heading">
      <div>
        <p className="dab-card-ensemble">{dab?.locked ? ensemble : 'DAB digital radio'}</p>
        <h3>{station?.label ?? (dab?.locked ? 'Choose a station' : 'Searching for a DAB ensemble…')}</h3>
      </div>
      {station && <span className="dab-codec-badge">{station.codec.toUpperCase()} · {station.bitrate_kbps} kb/s</span>}
    </header>
    {dab?.locked && <>
      <label>Station<select value={dab.selected ?? ''} disabled={pending || !dab.stations.length}
        onChange={event => void select(event)}>
        <option value="">Select a station</option>
        {dab.stations.map(station => <option key={station.id} value={station.id} disabled={!dab.codecs[station.codec]}>
          {station.label} · {station.codec.toUpperCase()} · {station.bitrate_kbps} kb/s
          {!dab.codecs[station.codec] ? ' (codec unavailable)' : ''}
        </option>)}
      </select></label>
      {station && <NowPlaying details={pending ? null : dab.now_playing} artwork={pending ? null : dab.station_logo}
        station={station.label} channelId={channel.id} />}
      {station && <p className="dab-audio-status">{dab.audio_locked ? 'Station audio decoded' : 'Waiting for station audio…'}</p>}
    </>}
    {dab && (!dab.codecs.dab || !dab.codecs['dab+']) && <p>Missing audio libraries: {
      [!dab.codecs.dab && 'libmpg123', !dab.codecs['dab+'] && 'libfdk-aac / libfec'].filter(Boolean).join(', ')
    }.</p>}
    {error && <p className="input-error" role="alert">{error}</p>}
  </div>;
}
