import {useEffect, useEffectEvent, useRef, useState} from 'react';
import {createChannelAudio} from './channelAudio.js';
import {
  channelTabId, channelTitle, defaultChannelSetting, filterLimits, fitsCapture, frequencyLimits, iqViewWidth, isAudioMode, isLegacyOrbitMode,
  MODES, NEW_CHANNEL_TAB, PRIMARY_CHANNEL_TAB, settingsFromDraft, snapFrequency, validSettings,
} from './channelSettings.js';
import {writeChannelSetting, writeExtraChannel, writeOrbitPeer} from './receiverApi.js';
import {AIRBAND_MODE, FULL_RANGE, sameRange} from './spectrumData.js';

const channelColors = ['#96b9ff', '#81e2bd', '#ffbe8b', '#d4adff', '#f5d873', '#80d9f0', '#f4a8c0'];
const BOOKMARK_TABS_KEY = 'usrp-spectrum-analyser.bookmark-tabs';

function readBookmarkTabs() {
  try {
    return JSON.parse(window.sessionStorage.getItem(BOOKMARK_TABS_KEY));
  } catch {
    return null;
  }
}

export function useChannelReceiver(receiverState, confirmSetting, surveyView, requestedFocus, bandAvailable, changeChannel, receiverId) {
  const legacyOrbit = isLegacyOrbitMode(receiverState?.settings?.mode);
  const state = legacyOrbit ? {...receiverState, settings: {...receiverState.settings, mode: 'vhf_qpsk'}} : receiverState;
  const player = useRef(null);
  const sending = useRef(false);
  const previousTab = useRef(null);
  const [pending, setPending] = useState(false);
  const [volume, setVolume] = useState(0.35);
  const [audio, setAudio] = useState(null);
  const [error, setError] = useState(null);
  const [edits, setEdits] = useState(null);
  const [liveEdit, setLiveEdit] = useState(null);
  const [lastSelection, setLastSelection] = useState(null);
  const [requestedTab, selectTab] = useState(null);
  const [newDraft, setNewDraft] = useState(null);
  const [bookmarkTabs, setBookmarkTabs] = useState(readBookmarkTabs);
  const bookmarkNames = bookmarkTabs?.receiverId === receiverId ? bookmarkTabs?.names : null;
  const capture = state?.capture && sameRange(state.capture.focus, requestedFocus) ? state.capture : null;
  const active = Boolean(state?.settings);
  const isAudio = isAudioMode(state?.settings?.mode);
  const revision = state?.revision;
  const center = surveyView ? (surveyView[0] + surveyView[1]) / 2 : undefined;
  const initial = state?.settings ?? lastSelection ?? defaultChannelSetting(center);
  const overrides = edits?.revision === revision ? edits?.fields : undefined;
  const draft = (active && liveEdit?.revision === revision && liveEdit?.draft) || {...initial, ...overrides};
  const selection = settingsFromDraft(draft);
  const extras = state?.channels ?? [];
  const canUseAirband = bandAvailable && Array.isArray(state?.additional_channels)
    && !extras.some(channel => channel.settings.mode === AIRBAND_MODE);
  const runningTabIds = [...(active ? [PRIMARY_CHANNEL_TAB] : []), ...extras.map(channel => channelTabId(channel.id))].join(' ');
  const tabs = [];

  function tabLabel(id, settings) {
    const name = bookmarkNames?.[id]?.replace(/(?:^|\s*·\s*|\s+)\d+(?:\.\d+)?\s*MHz\s*$/i, '').trim();
    return name ? {label: name, detail: `${settings.frequency_hz / 1e6} MHz`} : {label: channelTitle(settings)};
  }

  if (active || !extras.length || requestedTab === PRIMARY_CHANNEL_TAB) {
    tabs.push({id: PRIMARY_CHANNEL_TAB, ...(active ? tabLabel(PRIMARY_CHANNEL_TAB, state.settings) : {label: 'Tune channel'}),
      settings: state?.settings ?? selection, color: channelColors[0], running: active});
  }
  for (const channel of extras) {
    const id = channelTabId(channel.id);
    tabs.push({id, ...tabLabel(id, channel.settings),
      settings: channel.settings, color: channelColors[channel.id % channelColors.length], running: true, channel});
  }
  if (newDraft) {
    tabs.push({id: NEW_CHANNEL_TAB, label: 'New channel', settings: settingsFromDraft(newDraft), color: '#b2c5ce'});
  }
  const selectedTab = tabs.find(tab => tab.id === requestedTab)?.id ?? tabs[0].id;
  const markers = tabs.filter(tab => (tab.running || tab.id === selectedTab) && validSettings(tab.settings))
    .map(tab => {
      const bounds = tab.running ? capture?.window : FULL_RANGE;
      const limits = bounds && tab.settings.mode !== AIRBAND_MODE ? frequencyLimits(tab.settings, bounds) : null;
      return {...tab, limits: limits && limits.min <= limits.max ? limits : null,
        filterLimits: bounds ? filterLimits(tab.settings, bounds) : null};
    });

  function edit(fields, delay = 250) {
    if (active) {
      setLiveEdit({draft: {...draft, ...fields}, delay, revision});
      setError(null);
      return;
    }
    setEdits(previous => ({revision, fields: {...(previous?.revision === revision ? previous?.fields : null), ...fields}}));
  }

  function selectBookmark(settings, nextRevision) {
    const mode = isLegacyOrbitMode(settings.mode) ? 'vhf_qpsk' : settings.mode;
    const preset = {...settings, mode, squelch_dbfs: draft.squelch_dbfs, deemphasis_us: draft.deemphasis_us};
    setLastSelection(preset);
    setLiveEdit(null);
    setEdits({revision: nextRevision, fields: {...preset, modeExplicit: true}});
    selectTab(PRIMARY_CHANNEL_TAB);
    setError(null);
  }

  function selectBookmarkTab(id, title) {
    setBookmarkTabs(current => ({
      receiverId,
      names: {...(current?.receiverId === receiverId ? current?.names : null), [id]: title},
    }));
    selectTab(id);
  }

  useEffect(() => {
    if (!bookmarkNames) return;
    const running = new Set(runningTabIds.split(' '));
    const entries = Object.entries(bookmarkNames);
    const names = entries.filter(([id]) => running.has(id));
    if (names.length !== entries.length) {
      setBookmarkTabs(current => current?.names === bookmarkNames ? {...current, names: Object.fromEntries(names)} : current);
      return;
    }
    if (receiverId) {
      try {
        window.sessionStorage.setItem(BOOKMARK_TABS_KEY, JSON.stringify({receiverId, names: bookmarkNames}));
      } catch {
        // Bookmark labels still work when browser storage is restricted.
      }
    }
  }, [bookmarkNames, receiverId, runningTabIds]);

  useEffect(() => () => player.current?.close(), []);
  useEffect(() => {
    if (!active) setLiveEdit(null);
    if (!isAudio && !sending.current && player.current) {
      player.current.close();
      player.current = null;
      setAudio(null);
    }
  }, [active, isAudio]);

  function openAudio() {
    if (player.current && audio !== 'Could not start browser audio') return player.current;
    player.current?.close();
    player.current = null;
    try {
      player.current = createChannelAudio(volume, setAudio);
      setAudio('Buffering audio…');
    } catch {
      setAudio('Could not start browser audio');
    }
    return player.current;
  }

  function pauseAudio() {
    player.current?.close();
    player.current = null;
    setAudio(null);
  }

  async function configure(settings, playAudio = false, {additionalChannels, expectedRevision} = {}) {
    if (sending.current) return null;
    sending.current = true;
    setPending(true);
    setError(null);
    const output = playAudio && isAudioMode(settings?.mode) ? openAudio() : player.current;
    output?.reset(Infinity);
    if (output) setAudio('Buffering audio…');
    try {
      const result = await writeChannelSetting(expectedRevision === undefined ? settings : {
        settings, revision: expectedRevision,
        ...(additionalChannels === undefined ? {} : {additional_channels: additionalChannels}),
      });
      confirmSetting('listen', result);
      if (result.settings) setLastSelection(result.settings);
      if (!result.settings) setLiveEdit(null);
      if (settings === null) selectTab(current => current === PRIMARY_CHANNEL_TAB ? null : current);
      if (settings?.stop === 'full') {
        setNewDraft(null);
        selectTab(null);
      }
      if (isAudioMode(result.settings?.mode)) {
        output?.reset(result.audio_epoch);
        void output?.play();
      } else {
        pauseAudio();
      }
      return result;
    } catch (failure) {
      if (isAudio) {
        output?.reset(state.audio_epoch);
        void output?.play();
      } else {
        pauseAudio();
      }
      setError(failure.message);
      return false;
    } finally {
      sending.current = false;
      setPending(false);
    }
  }

  async function updateAdditionalChannels(update) {
    if (sending.current) return null;
    sending.current = true;
    setPending(true);
    setError(null);
    try {
      const result = await update();
      confirmSetting('listen', result);
      return result;
    } catch (failure) {
      setError(failure.message);
      return false;
    } finally {
      sending.current = false;
      setPending(false);
    }
  }

  function configureExtra(settings, channel) {
    return updateAdditionalChannels(() => writeExtraChannel(settings, channel));
  }

  async function configureOrbitPeer(frequency) {
    const result = await updateAdditionalChannels(() => writeOrbitPeer(frequency));
    if (result) selectTab(result.peer_channel_id == null ? PRIMARY_CHANNEL_TAB : channelTabId(result.peer_channel_id));
    return result;
  }

  function addChannel() {
    if (selectedTab !== NEW_CHANNEL_TAB) previousTab.current = selectedTab;
    if (!newDraft) {
      const frequency = capture?.center_hz ?? center ?? selection.frequency_hz;
      setNewDraft(defaultChannelSetting(frequency > 0 ? frequency : undefined));
    }
    selectTab(NEW_CHANNEL_TAB);
    setError(null);
  }

  function editNew(fields) {
    setNewDraft(current => ({...current, ...fields}));
  }

  function finishAdding(channel) {
    setNewDraft(null);
    selectTab(channel ? channelTabId(channel.id) : previousTab.current);
  }

  async function closeChannelTab(id) {
    const index = tabs.findIndex(tab => tab.id === id);
    const tab = tabs[index];
    if (!tab || sending.current || (!tab.running && id !== NEW_CHANNEL_TAB)) return;
    let next = (tabs[index + 1] ?? tabs[index - 1])?.id ?? null;
    if (id === NEW_CHANNEL_TAB) {
      setNewDraft(null);
      if (tabs.some(item => item.id === previousTab.current)) next = previousTab.current;
    } else {
      const result = tab.channel ? await configureExtra(null, tab.channel) : await configure(null);
      if (!result) return;
    }
    selectTab(current => current === id || (current === null && selectedTab === id) ? next : current);
  }

  const applyLiveEdit = useEffectEvent(async editToApply => {
    const settings = settingsFromDraft(editToApply.draft);
    if (!state?.settings || editToApply.revision !== revision || !validSettings(settings)) return;
    const airband = settings.mode === AIRBAND_MODE;
    const ready = airband ? canUseAirband : fitsCapture(settings, capture);
    if (!ready) return;
    const unchanged = Object.keys(settings).every(field => settings[field] === state.settings[field]);
    const result = unchanged && !state.error ? true : await changeChannel(settings,
      () => configure(settings, false, {expectedRevision: editToApply.revision}));
    setLiveEdit(current => {
      if (result === null) return current;
      if (current === editToApply) return result ? null : {...current, failed: true};
      if (result?.revision !== undefined && current?.revision === editToApply.revision) {
        return {...current, revision: result.revision};
      }
      return current;
    });
  });

  const [captureLow, captureHigh] = capture?.window ?? [];
  useEffect(() => {
    if (!active || !liveEdit || pending) return;
    if (liveEdit.revision !== revision) {
      setLiveEdit(null);
      setError('The channel selection changed. Apply the change again.');
      return;
    }
    if (liveEdit.failed) return;
    const timer = setTimeout(() => void applyLiveEdit(liveEdit), liveEdit.delay);
    return () => clearTimeout(timer);
  }, [active, liveEdit, pending, revision, captureLow, captureHigh, canUseAirband]);

  function tuneAt(frequency) {
    if (selectedTab === NEW_CHANNEL_TAB) {
      if (newDraft.mode === AIRBAND_MODE) return;
      const tune = settingsFromDraft(newDraft);
      const width = tune.filter_hz || MODES[tune.mode].width;
      const frequency_hz = snapFrequency(frequency, frequencyLimits({...tune, filter_hz: width}, FULL_RANGE));
      editNew({frequency_hz, frequency_text: undefined});
      return;
    }
    if (selectedTab !== PRIMARY_CHANNEL_TAB) return tuneMarker(selectedTab, frequency);
    if (draft.mode === AIRBAND_MODE || state?.settings?.mode === AIRBAND_MODE) return;
    const picked = active || overrides?.modeExplicit ? draft : defaultChannelSetting(frequency);
    const changedMode = picked.mode !== draft.mode;
    const width = changedMode ? picked.filter_hz : settingsFromDraft(draft).filter_hz || MODES[picked.mode].width;
    const hz = snapFrequency(frequency, frequencyLimits({mode: picked.mode, filter_hz: width}, FULL_RANGE));
    if (active) {
      const next = {...settingsFromDraft(draft), frequency_hz: hz};
      if (fitsCapture(next, capture)) edit({frequency_hz: hz, frequency_text: undefined}, 0);
      else setError('The entire channel must fit in the current IQ capture.');
    } else {
      const mode = changedMode ? {mode: picked.mode, filter_hz: picked.filter_hz, filter_text: undefined} : {};
      edit({...mode, frequency_hz: hz, frequency_text: undefined});
    }
  }

  async function applyMarker(marker, field, value) {
    if (sending.current) return false;
    if (value === marker.settings[field]) return true;
    if (!marker.running) {
      const text = field === 'frequency_hz' ? 'frequency_text' : 'filter_text';
      const change = marker.id === NEW_CHANNEL_TAB ? editNew : edit;
      change({[field]: value, [text]: undefined});
      return true;
    }
    const next = {...marker.settings, [field]: value};
    if (marker.channel) return configureExtra(next, marker.channel);
    const result = await configure(next, false, {expectedRevision: revision});
    if (result) setLiveEdit(null);
    return result;
  }

  function tuneMarker(id, frequency) {
    const marker = markers.find(item => item.id === id);
    return marker?.limits ? applyMarker(marker, 'frequency_hz', snapFrequency(frequency, marker.limits)) : false;
  }

  function resizeMarker(id, width, original) {
    const marker = markers.find(item => item.id === id);
    if (!marker?.filterLimits) return false;
    if (['mode', 'frequency_hz', 'filter_hz'].some(field => marker.settings[field] !== original[field])) {
      setError('The channel selection changed. Resize the filter again.');
      return false;
    }
    return applyMarker(marker, 'filter_hz', snapFrequency(width, marker.filterLimits));
  }

  const shown = state?.settings ?? selection;
  const additional = legacyOrbit ? (state.orbit_activity ?? []).filter(carrier => carrier.frequency_hz !== shown.frequency_hz)
    .map(({frequency_hz}) => ({...shown, frequency_hz})) : state?.additional_channels ?? [];
  const channels = [...markers.map(marker => marker.settings), ...additional]
    .filter(settings => settings.mode !== AIRBAND_MODE);
  return {selection, active, hasActive: active || extras.length > 0, state, capture, pending, error, configure,
    iqViewWidth: iqViewWidth(surveyView ?? capture?.focus, capture),
    configureExtra, configureOrbitPeer, tuneAt, tuneMarker, resizeMarker, volume, audio, draft, edit, channels, tabs, markers,
    selectedTab, selectTab,
    newDraft, addChannel, editNew, finishAdding, closeChannelTab,
    setOrbitChannels: (primary, channels) => configure(primary, false, {additionalChannels: channels, expectedRevision: revision}),
    selectBookmark, selectBookmarkTab,
    play: () => void openAudio()?.play(), pause: pauseAudio,
    changeVolume(value) {
      setVolume(value);
      player.current?.volume(value);
    }};
}
