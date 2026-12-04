import {decodeDetail} from './spectrumData.js';

async function fetchJson(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) throw new Error('Receiver returned HTTP ' + response.status);
  return response.json();
}

export function fetchSweep(signal) {
  return fetchJson('/api/sweep', {signal});
}

export function fetchGainStages(signal) {
  return fetchJson('/api/gain-stages', {signal});
}

export function fetchAcarsLog(signal) {
  return fetchJson('/api/listen/acars', {signal});
}

export function fetchPagingLog(signal) {
  return fetchJson('/api/listen/paging', {signal});
}

export function fetchTelemetryLog(signal) {
  return fetchJson('/api/listen/telemetry', {signal});
}

export function fetchBurstFskLog(signal) {
  return fetchJson('/api/listen/burst-fsk', {signal});
}

export function fetchRamsesDevices(channelId, signal) {
  const channel = channelId == null ? '' : `/channels/${channelId}`;
  return fetchJson(`/api/listen${channel}/ramses-devices`, {signal});
}

export function fetchBandTimeline(signal) {
  return fetchJson('/api/band-monitor', {signal});
}

export function deleteBandTimeline() {
  return fetchJson('/api/band-monitor', {method: 'DELETE'});
}

export function writeReceiverSetting(setting, value, signal) {
  return fetchJson('/api/' + setting, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(value),
    signal,
  });
}

async function configureReceiver(path, value, failure) {
  const response = await fetch(path, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(value),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || failure);
  return result;
}

export function writeChannelSetting(value) {
  return configureReceiver('/api/listen', value, 'Channel request failed');
}

export function writeExtraChannel(settings, channel) {
  return configureReceiver(channel ? `/api/listen/channels/${channel.id}` : '/api/listen/channels',
    channel ? {settings, revision: channel.revision} : settings, 'Channel request failed');
}

export function writeOrbitPeer(frequency_hz) {
  return configureReceiver('/api/listen/orbit-peer', {frequency_hz}, 'Could not tune the Orbit peer');
}

export function writeDabStation(station, revision, channelId) {
  const path = channelId == null ? '/api/listen' : `/api/listen/channels/${channelId}`;
  return configureReceiver(`${path}/dab-station`, {station, revision}, 'Could not select the DAB station');
}

export function controlOrbitCapture(action, {revision, orbitGeneration} = {}) {
  return configureReceiver('/api/listen/orbit-capture', {action, revision, orbit_generation: orbitGeneration},
    'Orbit capture request failed');
}

/** A null result means the four-frame server cache already evicted this sweep. */
export async function fetchDetail(frame, signal, previousNumber) {
  const options = new URLSearchParams();
  if (frame.peaks) options.set('peaks', '1');
  if (frame.image_set) options.set('image', '1');
  if (frame.waterfall_peaks) options.set('waterfall_after', String(previousNumber ?? frame.number - 1));
  const query = options.size ? '?' + options : '';
  const response = await fetch('/api/detail/' + frame.number + query, {signal});
  if (response.status === 404) return null;
  if (!response.ok) throw new Error('Spectrum detail returned HTTP ' + response.status);
  return decodeDetail(frame, await response.arrayBuffer());
}
