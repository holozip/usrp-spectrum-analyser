import {AIRBAND_MODE, AIRBAND_RANGE, AIRBAND_TITLE, channelEdges, FULL_RANGE} from './spectrumData.js';

const airbandWidth = AIRBAND_RANGE[1] - AIRBAND_RANGE[0];
export const PRIMARY_CHANNEL_TAB = 'channel-primary';
export const NEW_CHANNEL_TAB = 'channel-new';
export const BURST_FSK_MODES = ['zigbee_100k', 'fsk_4800', 'fsk_2000', 'ramses'];

export const MODES = {
  usb: {label: 'USB · Upper sideband', width: 2700, min: 500, max: 4000},
  lsb: {label: 'LSB · Lower sideband', width: 2700, min: 500, max: 4000},
  nfm: {label: 'NFM · Narrow FM', width: 12500, min: 8000, max: 30000},
  wfm: {label: 'WFM · Broadcast FM mono', width: 200000, min: 140000, max: 240000},
  wfm_stereo: {label: 'WFM Stereo · Broadcast FM', width: 220000, min: 160000, max: 300000},
  am: {label: 'AM · Amplitude modulation', width: 10000, min: 3000, max: 20000},
  acars: {label: 'ACARS · Aircraft data link', width: 10000, min: 8000, max: 20000},
  pager: {label: 'Pager · POCSAG / FLEX', width: 20000, min: 10000, max: 25000},
  telemetry: {label: 'Telemetry · VHF pulse packets', width: 20000, min: 10000, max: 25000},
  zigbee_100k: {label: 'GB Smart Energy Zigbee · 100 ksymbol/s', width: 200000, min: 160000, max: 240000},
  fsk_4800: {label: '2DD4 FSK · 4.8 kbit/s', width: 120000, min: 100000, max: 160000},
  fsk_2000: {label: '2DD4 FSK · 2 kbit/s', width: 70000, min: 55000, max: 90000},
  ramses: {label: 'RAMSES · Honeywell 38.4 kbaud', width: 180000, min: 160000, max: 240000},
  vhf_qpsk: {label: 'Orbit LN · VHF QPSK / 64-QAM', width: 12500, min: 12500, max: 25000},
  [AIRBAND_MODE]: {label: AIRBAND_TITLE, width: airbandWidth, min: airbandWidth, max: airbandWidth},
  iq: {label: 'IQ · Complex samples', width: 25000, min: 1000, max: 56000000},
  dab: {label: 'DAB / DAB+ · Digital radio', width: 1640000, min: 1640000, max: 1640000},
};

const legacyIqPresets = {
  iq_wide: {width: 320000, min: 280000, max: 400000},
  iq_dab: MODES.dab,
};

export function isIqMode(mode) {
  return mode === 'iq';
}

export function isAudioMode(mode) {
  return Boolean(mode && !isLegacyOrbitMode(mode) && !isIqMode(mode)
    && !['acars', 'pager', 'telemetry', 'vhf_qpsk', AIRBAND_MODE, ...BURST_FSK_MODES].includes(mode));
}

export function isLegacyOrbitMode(mode) {
  return mode === 'orbit_ln' || mode === 'orbit_duplex';
}

export function channelTitle(settings) {
  const name = MODES[settings.mode].label.split(' · ')[0];
  return settings.mode === AIRBAND_MODE ? name : `${settings.frequency_hz / 1e6} MHz · ${name}`;
}

export function channelTabId(id) {
  return `channel-${id}`;
}

export function frequencyLimits(settings, [low, high]) {
  const [left, right] = channelEdges({...settings, frequency_hz: 0});
  const step = settings.mode === 'usb' || settings.mode === 'lsb' ? 10 : 100;
  return {min: Math.ceil(low - left), max: Math.floor(high - right), step};
}

export function snapFrequency(frequency, {min, max, step}) {
  return Math.max(min, Math.min(max, Math.round(frequency / step) * step));
}

export function filterLimits(settings, [low, high]) {
  const {min, max} = MODES[settings.mode];
  const lower = settings.frequency_hz - low;
  const upper = high - settings.frequency_hz;
  const room = settings.mode === 'usb' ? upper : settings.mode === 'lsb' ? lower : 2 * Math.min(lower, upper);
  const limit = Math.min(max, Math.floor(room));
  return min < limit ? {min, max: limit, step: 1} : null;
}

export function defaultChannelSetting(frequency, mode, bandwidth) {
  frequency ??= 98100000;
  mode ??= frequency >= 87500000 && frequency <= 108000000 ? 'wfm' : 'nfm';
  const legacyIq = Object.hasOwn(legacyIqPresets, mode);
  const preset = legacyIq ? legacyIqPresets[mode] : MODES[mode];
  const filter = Math.round(bandwidth);
  return {frequency_hz: Math.round(frequency), mode: legacyIq ? 'iq' : mode,
    filter_hz: filter >= preset.min && filter <= preset.max ? filter : preset.width,
    squelch_dbfs: null, deemphasis_us: 50};
}

export function bookmarkChannelSetting(bookmark) {
  const label = bookmark.modulation.toLowerCase().trim();
  const mode = ['nfm', 'fm-n', 'narrow fm'].includes(label) ? 'nfm'
    : ['wfm', 'fm-w', 'wide fm', 'broadcast fm', 'broadcast fm mono'].includes(label) ? 'wfm'
      : ['fm stereo', 'wfm stereo', 'broadcast fm stereo', 'wfm_st'].includes(label) ? 'wfm_stereo'
      : ['pocsag', 'flex', 'pocsag / flex'].includes(label) ? 'pager'
      : isLegacyOrbitMode(label) || ['orbit ln', 'vhf qpsk'].includes(label) ? 'vhf_qpsk'
      : Object.hasOwn(legacyIqPresets, label) || (label !== AIRBAND_MODE && Object.hasOwn(MODES, label)) ? label : undefined;
  return defaultChannelSetting(bookmark.frequency_hz, mode, bookmark.bandwidth_hz);
}

export function settingsFromDraft(draft) {
  if (draft.mode === AIRBAND_MODE) {
    const [low, high] = AIRBAND_RANGE;
    return defaultChannelSetting((low + high) / 2, AIRBAND_MODE);
  }
  return {mode: draft.mode,
    frequency_hz: Math.round(Number(draft.frequency_text ?? draft.frequency_hz / 1e6) * 1e6),
    filter_hz: Math.round(Number(draft.filter_text ?? draft.filter_hz / 1000) * 1000),
    squelch_dbfs: !isAudioMode(draft.mode) || draft.squelch_dbfs == null || draft.squelch_dbfs === ''
      ? null : Number(draft.squelch_dbfs),
    deemphasis_us: draft.deemphasis_us};
}

export function validSettings(settings) {
  const {min, max} = MODES[settings.mode];
  const [low, high] = channelEdges(settings);
  const squelch = settings.squelch_dbfs;
  return low >= FULL_RANGE[0] && high <= FULL_RANGE[1] && settings.filter_hz >= min && settings.filter_hz <= max
    && (squelch === null || (Number.isInteger(squelch) && squelch >= -140 && squelch <= 0));
}


export function fitsCapture(selection, capture) {
  if (!capture || !(selection.filter_hz > 0)) return false;
  const [low, high] = channelEdges(selection);
  return low >= capture.window[0] && high <= capture.window[1];
}

export function iqViewWidth(view, capture) {
  if (!capture || !view) return null;
  const low = Math.max(view[0], capture.window[0]);
  const high = Math.min(view[1], capture.window[1]);
  const width = Math.min(MODES.iq.max, Math.floor(high - low));
  return width >= MODES.iq.min ? width : null;
}
