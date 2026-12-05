import {lazy, Suspense, useEffect, useEffectEvent, useMemo, useRef, useState} from 'react';
import {BookmarkPanel} from './BookmarkPanel.jsx';
import {antennaLabel, ReceiverControls} from './ReceiverControls.jsx';
import {useReceiverSetting} from './useReceiverSetting.js';
import {SpectrumPanel} from './SpectrumPanel.jsx';
import {AIRBAND_MODE, channelEdges, clamp, constrainRange, FULL_RANGE, minimumSpan, sameRange} from './spectrumData.js';
import {useFocusRequest} from './useFocusRequest.js';
import {useSweep} from './useSweep.js';
import {useArchiveBounds, useArchiveView} from './useSpectrumArchive.js';
import {useBookmarks} from './useBookmarks.js';
import {observeBookmarkNavigation} from './bookmarkNavigation.js';
import {newBookmarkDraft} from './bookmarkSelection.js';
import {ChannelPanel} from './ChannelPanel.jsx';
import {bookmarkChannelSetting, channelTabId, fitsCapture, PRIMARY_CHANNEL_TAB, validSettings} from './channelSettings.js';
import {fetchBookmark, fetchSweep} from './receiverApi.js';
import {useChannelReceiver} from './useChannelReceiver.js';
import {useBandPlayback} from './useBandPlayback.js';
import {SidebarDivider, savedSidebarWidth} from './SidebarDivider.jsx';
import {SidebarTabs, SidebarTabPanel} from './SidebarTabs.jsx';
import {SurveyPanel} from './SurveyPanel.jsx';

const OutputWorkspace = lazy(() => import('./OutputWorkspace.jsx'));

function BandPlayer({playback}) {
  const {player, selected, audioError, events, previousClip, skipClip, canGoPrevious, canSkip} = playback;
  return <div className="band-player" role="group" aria-label="Airband playback" hidden={!selected && !audioError}>
    {selected && <span>Airband recording · Channel {(selected.channel_hz / 1e6).toFixed(3)}</span>}
    <audio ref={player} controls preload="none" hidden={!selected} aria-label="Recorded transmission" {...events} />
    {selected && <div className="band-player-actions">
      <button type="button" disabled={!canGoPrevious} onClick={previousClip}>Previous clip</button>
      <button type="button" disabled={!canSkip} onClick={skipClip}>Skip clip</button>
    </div>}
    {audioError && <p role="alert">{audioError}</p>}
  </div>;
}

function connectionStatus(latest, frozen, disconnected) {
  if (disconnected) return 'Disconnected · Retrying';
  if (!latest) return 'Connecting';
  const mode = latest.demo ? 'Demo' : latest.fpga ? 'B210 FPGA' : 'B210';
  if (latest.error) return mode + ' · Retrying';
  if (frozen) return mode + ' · Display paused';
  if (latest.survey_running) return mode + ' · Survey running';
  return mode + (latest.continuous ? ' · Continuous capture' : ' · Sweeping');
}

function captureDescription(shown, view) {
  if (!shown?.number) return 'Waiting for the first sweep';
  let description;
  if (shown.continuous) {
    const [low, high] = view ?? FULL_RANGE;
    const span = high - low;
    const visibleSpan = span < 1e6
      ? (span / 1e3).toLocaleString(undefined, {maximumFractionDigits: 3}) + ' kHz'
      : (span / 1e6).toLocaleString(undefined, {maximumFractionDigits: 2}) + ' MHz';
    const sampleRate = (shown.rate_hz / 1e6).toLocaleString(undefined, {maximumFractionDigits: 3});
    description = 'Fixed tuning · ' + visibleSpan + ' view · ' + sampleRate + ' MS/s capture';
    if (shown.master_clock_hz) description += ' · ' + (shown.master_clock_hz / 1e6) + ' MHz clock';
    description += ' · ' + shown.fft_size.toLocaleString() + '-point FFT';
    if (shown.full_window && span >= shown.high - shown.low - 1) description += ' · DC and filter edges visible';
    if (shown.gaps) description += ' · RX gaps ' + shown.gaps;
  } else {
    const focused = shown.low > FULL_RANGE[0] || shown.high < FULL_RANGE[1];
    description = (focused ? 'Focused sweep' : 'Full sweep') + ' · '
      + shown.hops + ' hops · ' + shown.seconds + ' s per pass';
  }
  const averages = shown.fft_averages;
  if (averages != null) description += ' · ' + averages + (averages === 1 ? ' average' : ' averages');
  if (shown.antenna) description += ' · ' + antennaLabel(shown.antenna);
  return description;
}

function detailStatus({latest, shown, frozen, view, shownView, reviewing}, antenna, gain, averages, imageEnabled) {
  if (!latest) return 'Each trace combines sequential receiver captures.';
  if (reviewing) return captureDescription(shown, shownView);
  if (latest.survey_running) return 'The survey has receiver control. The chart shows the last regular capture.';
  if (antenna.pendingValue !== null || (latest.requested_antenna && latest.antenna !== latest.requested_antenna)) {
    return 'Switching RX antenna…';
  }
  if (gain.pendingValue !== null || (!latest.demo && latest.gain != null
      && latest.gain !== Math.trunc(latest.requested_gain))) return 'Applying RX gain…';
  if (latest.number && !frozen && !latest.listen?.settings && !latest.listen?.channels?.length && !latest.band_monitor?.enabled
      && !sameRange(latest.capture_focus, view)) {
    return 'Updating frequency range…';
  }
  if (averages.pendingValue !== null || (latest.fft_averages != null
      && latest.fft_averages !== latest.requested_averages)) return 'Applying FFT averages…';

  let image = '';
  if (imageEnabled && latest.continuous) image = ' · Image rejection available in swept views';
  else if (imageEnabled && !shown?.imageSet) image = ' · Waiting for three sweeps';
  else if (shown?.imageSet) image = ' · One result per three sweeps';
  return captureDescription(shown, shownView) + image;
}

function bookmarkCaptureRange(bookmark, settings, sweep, running) {
  if (sweep.band_monitor?.enabled) throw new Error('The bookmark is outside the Air Band Monitor capture');
  const edges = [settings, ...running].map(channelEdges);
  const low = Math.min(...edges.map(([start]) => start));
  const high = Math.max(...edges.map(([, stop]) => stop));
  const demoLimit = sweep.listen.orbit_peers?.some(peer => peer.peer_configured) ? 24e6 : 2e6;
  const limit = sweep.demo ? demoLimit : Math.max(0, ...(sweep.fixed_tuning_spans_hz ?? []));
  if (high - low > limit) throw new Error(running.length
    ? 'The bookmark and running channels cannot fit in one IQ capture'
    : 'The receiver cannot open a continuous IQ capture for this bookmark');
  const span = Math.max(30e3, 3 * (bookmark.bandwidth_hz ?? 2e6 / 3), 3 * settings.filter_hz);
  const margin = running.length ? 100e3 : Math.max(0, (span - (high - low)) / 2);
  const padding = Math.min(margin, Math.floor((limit - (high - low)) / 2));
  return constrainRange(low - padding, high + padding, 0);
}

export default function Dashboard() {
  // Before the first local gesture, use the focus the Python receiver reports on connection.
  const [localView, previewRange] = useState(undefined);
  const [archiveTime, setArchiveTime] = useState(null);
  const sweep = useSweep(localView, archiveTime == null);
  const {latest, shown, view, shownView, frozen, reviewing, displayHistory, disconnected,
    toggleFreeze, confirmSetting} = sweep;
  const archiveBounds = useArchiveBounds(latest?.spectrum_archive);
  const [archiveHeight, setArchiveHeight] = useState(160);
  const archiveActive = archiveTime != null && archiveBounds?.first != null;
  useEffect(() => {
    if (archiveTime != null && archiveBounds?.first == null) setArchiveTime(null);
  }, [archiveTime, archiveBounds?.first]);
  const [viewOnly, setViewOnly] = useState(false);
  const [inspectionView, setInspectionView] = useState(undefined);
  const frozenFullBand = frozen && shown?.low === FULL_RANGE[0] && shown?.high === FULL_RANGE[1];
  const inspecting = viewOnly || reviewing || frozenFullBand || archiveActive;
  const [captureLow, captureHigh] = archiveActive ? FULL_RANGE : [shown?.low, shown?.high];
  const captureBounds = useMemo(() => inspecting && captureLow < captureHigh ? [captureLow, captureHigh] : null,
    [inspecting, captureLow, captureHigh]);
  const requestedView = inspectionView === undefined ? shownView : inspectionView;
  const minimum = archiveActive ? 8 * archiveBounds.bin_hz : minimumSpan(shown);
  const frequencyView = useMemo(() => {
    if (!captureBounds) return shownView;
    const [low, high] = requestedView ?? captureBounds;
    if (high <= captureBounds[0] || low >= captureBounds[1]) {
      return constrainRange(...captureBounds, minimum, captureBounds);
    }
    return constrainRange(low, high, minimum, captureBounds);
  }, [captureBounds, minimum, requestedView, shownView]);
  const [plotLow, plotHigh] = frequencyView ?? FULL_RANGE;
  const {result: archiveView, loading: archiveLoading, error: archiveError} = useArchiveView(
    archiveActive ? archiveTime : null, plotLow, plotHigh, archiveHeight);
  const archive = archiveActive ? {
    bounds: archiveBounds, time: archiveTime, seek: setArchiveTime, loading: archiveLoading, error: archiveError,
    activityLow: plotLow, activityHigh: plotHigh,
    shown: archiveView?.header.time, close: () => setArchiveTime(null),
    waterfall: archiveView?.waterfall,
    step: direction => {
      const time = direction < 0 ? archiveView?.header.previous : archiveView?.header.next;
      if (time != null) setArchiveTime(time);
    },
  } : null;
  const band = latest?.band_monitor;
  const bandPlayback = useBandPlayback(band?.revision, band?.archive_id);
  const focus = useFocusRequest();
  const channel = useChannelReceiver(latest?.listen, confirmSetting, view, band?.enabled ? band.range_hz : latest?.focus,
    band?.available, changeChannel, band?.archive_id);
  const [panelChoice, setPanelChoice] = useState(undefined);
  const [sidebarWidth, setSidebarWidth] = useState(savedSidebarWidth);
  const [bookmarksOpened, setBookmarksOpened] = useState(false);
  const [outputVisited, setOutputVisited] = useState(false);
  const [outputType, setOutputType] = useState('all');
  const [selectedBookmarks, setSelectedBookmarks] = useState(null);
  const [bookmarkDraft, setBookmarkDraft] = useState(null);
  const [bookmarkBusy, setBookmarkBusy] = useState(false);
  const [bookmarkError, setBookmarkError] = useState(null);
  const activeTab = panelChoice === undefined && channel.hasActive ? 'channel' : panelChoice ?? null;
  const bookmarksVisible = Boolean(activeTab) && bookmarksOpened;
  const bookmarks = useBookmarks(bookmarksVisible);
  const navigationRevision = useRef(undefined);
  const localNavigation = useRef(0);
  const bookmarksToggle = useRef(null);
  const channelToggle = useRef(null);
  const outputToggle = useRef(null);
  const surveyToggle = useRef(null);
  const workspace = useRef(null);
  const sidebar = useRef(null);
  const focusTab = useRef(null);
  const revision = latest?.navigation_revision;
  const receiverFocus = latest?.focus;
  const cancelFocusDelay = focus.cancelDelay;
  const selectRecalledChannel = useEffectEvent(() => {
    if (latest?.bookmark_channel && channel.state?.available) {
      channel.selectBookmark(latest.bookmark_channel, latest.listen.revision);
      setPanelChoice(current => current ?? 'channel');
    }
  });

  useEffect(() => {
    if (activeTab && focusTab.current === activeTab) {
      focusTab.current = null;
      sidebar.current.querySelector(`#${activeTab}-tab`)?.focus();
    }
  }, [activeTab]);

  useEffect(() => {
    // The initial revision is historical: retain the connection's normal focus.
    const observed = observeBookmarkNavigation(navigationRevision.current, revision);
    navigationRevision.current = observed.revision;
    if (observed.recall) {
      localNavigation.current++;
      cancelFocusDelay();
      previewRange(receiverFocus ?? null);
      selectRecalledChannel();
    }
  }, [revision, receiverFocus, cancelFocusDelay]);
  const antenna = useReceiverSetting('antenna', 'requested_antenna', confirmSetting,
    'Could not change RX antenna. Select an input to retry.');
  const gain = useReceiverSetting('gain', 'requested_gain', confirmSetting,
    'Could not change RX gain. Adjust the slider or press Enter to retry.');
  const averages = useReceiverSetting('averages', 'requested_averages', confirmSetting,
    'Could not change FFT averages. Press Enter or leave the field to retry.');
  const imageSetting = useReceiverSetting('image-reject', 'image_reject_requested', confirmSetting,
    'Could not change image rejection. Select Image reject to retry.');

  const imageEnabled = imageSetting.pendingValue ?? latest?.image_reject_requested ?? false;
  const image = {
    enabled: imageEnabled,
    available: Boolean(latest?.image_reject_available),
    pending: imageSetting.pendingValue !== null,
    toggle: () => void imageSetting.save(!imageEnabled),
  };
  const error = latest?.antenna_error || latest?.error || antenna.error || focus.error || gain.error || imageSetting.error;

  function commitRange(range, delay) {
    localNavigation.current++;
    previewRange(range);
    focus.request(range, delay);
  }

  function toggleViewOnly() {
    if (!viewOnly) setInspectionView(undefined);
    setViewOnly(!viewOnly);
  }

  function inspectRange(range) {
    setInspectionView(sameRange(range, captureBounds) ? null : range);
  }

  async function stopListening(full = false) {
    if (!full) {
      await channel.configure(null);
      return;
    }
    await focus.settle();
    const result = await channel.configure({stop: 'full'});
    if (result) {
      localNavigation.current++;
      confirmSetting('focus', result.survey_focus);
      previewRange(result.survey_focus);
    }
  }

  async function changeChannel(settings, configure) {
    const airband = settings?.mode === AIRBAND_MODE;
    const started = airband ? ++localNavigation.current : null;
    if (airband) await focus.settle();
    const result = await configure();
    if (airband && result) {
      confirmSetting('focus', result.survey_focus);
      if (started === localNavigation.current) previewRange(result.survey_focus);
    }
    return result;
  }

  function startChannel(settings, playAudio = false) {
    return changeChannel(settings, () => channel.configure(settings, playAudio));
  }

  function changeExtraChannel(settings, existing) {
    return changeChannel(settings, () => channel.configureExtra(settings, existing));
  }

  function closeChannelTab(id) {
    setPanelChoice(current => current === undefined ? 'channel' : current);
    return channel.closeChannelTab(id);
  }

  async function openOrbitPeer(frequency) {
    const started = ++localNavigation.current;
    await focus.settle();
    if (started !== localNavigation.current) return;
    const result = await channel.configureOrbitPeer(frequency);
    if (!result) return;
    confirmSetting('focus', result.survey_focus);
    if (started === localNavigation.current) previewRange(result.survey_focus);
  }

  async function addBookmarkChannel(bookmark) {
    const settings = bookmarkChannelSetting(bookmark);
    if (!validSettings(settings)) throw new Error('The bookmarked passband is outside the receiver range');
    const started = ++localNavigation.current;
    await focus.settle();
    const sweep = await fetchSweep(AbortSignal.timeout(5000));
    if (started !== localNavigation.current) return;
    let state = sweep.listen;
    const channels = [state, ...state.channels].filter(item => item.settings);
    const sameChannel = tune => tune?.frequency_hz === settings.frequency_hz && tune.mode === settings.mode;
    const samePassband = tune => sameChannel(tune) && tune.filter_hz === settings.filter_hz;
    const existing = channels.find(item => samePassband(item.settings));
    if (state.additional_channels?.some(sameChannel)) {
      throw new Error('This frequency is already configured as an additional carrier on the primary Orbit channel');
    }
    if (!existing && settings.mode === 'vhf_qpsk' && channels.some(item => sameChannel(item.settings))) {
      throw new Error('An Orbit channel at this frequency already uses a different filter');
    }
    const requested = sweep.band_monitor?.enabled ? sweep.band_monitor.range_hz : sweep.focus;
    if (!sameRange(state.capture?.focus, requested) || !fitsCapture(settings, state.capture)) {
      const running = [...channels.map(item => item.settings), ...(state.additional_channels ?? [])]
        .filter(tune => fitsCapture(tune, state.capture));
      const range = bookmarkCaptureRange(bookmark, settings, sweep, running);
      previewRange(range);
      focus.request(range);
      const deadline = performance.now() + 20000;
      while (started === localNavigation.current) {
        const current = await fetchSweep(AbortSignal.timeout(5000));
        if (sameRange(current.listen.capture?.focus, range) && fitsCapture(settings, current.listen.capture)) {
          state = current.listen;
          break;
        }
        if (performance.now() >= deadline) throw new Error(current.error || 'The receiver is still waiting for the IQ capture');
        await new Promise(resolve => setTimeout(resolve, 250));
      }
    }
    if (started !== localNavigation.current) return;
    if (existing) {
      const selected = existing.id == null ? state : state.channels.find(item => item.id === existing.id);
      if (!samePassband(selected?.settings)) throw new Error('The matching channel changed while waiting for capture');
      confirmSetting('listen', state);
      channel.selectBookmarkTab(existing.id == null ? PRIMARY_CHANNEL_TAB : channelTabId(existing.id), bookmark.title);
    } else {
      const result = await changeExtraChannel(settings);
      if (result) channel.selectBookmarkTab(channelTabId(result.channels.at(-1).id), bookmark.title);
    }
    showPanel('channel');
  }

  async function performBookmarkAction(action, errorMessage) {
    if (bookmarkBusy) return false;
    setBookmarkBusy(true);
    setBookmarkError(null);
    try {
      await action();
      return true;
    } catch (failure) {
      setBookmarkError(`${errorMessage}: ${failure.message}. Try again.`);
      return false;
    } finally {
      setBookmarkBusy(false);
    }
  }

  function showPanel(id, moveFocus = true) {
    focusTab.current = moveFocus && id !== activeTab ? id : null;
    if (id === 'bookmarks') setBookmarksOpened(true);
    if (id === 'output') setOutputVisited(true);
    setPanelChoice(id);
  }

  function openOutput(type) {
    if (type) setOutputType(type);
    showPanel('output');
  }

  function closeSidebar() {
    if (activeTab === 'bookmarks') {
      if (bookmarkDraft?.saving) return;
      setBookmarkDraft(null);
      setBookmarkError(null);
    }
    setPanelChoice(null);
    setBookmarksOpened(false);
    const shortcuts = {bookmarks: bookmarksToggle, channel: channelToggle, output: outputToggle, survey: surveyToggle};
    shortcuts[activeTab]?.current?.focus();
  }

  function togglePanel(id) {
    if (activeTab === id) closeSidebar();
    else showPanel(id);
  }

  function editBookmark(bookmark = null, selecting = false) {
    const range = frequencyView ?? FULL_RANGE;
    setBookmarkDraft({...newBookmarkDraft(bookmark, (range[0] + range[1]) / 2), selecting: selecting || Boolean(bookmark)});
    showPanel('bookmarks');
    setSelectedBookmarks(null);
  }

  function changeBookmarkDraft(fields) {
    setBookmarkDraft(previous => previous ? {...previous, ...fields} : previous);
  }

  const bookmarkSelection = activeTab === 'bookmarks' && bookmarkDraft?.selecting && !bookmarkDraft.saving ? {
    draft: bookmarkDraft, change: changeBookmarkDraft, cancel: () => setBookmarkDraft(null),
  } : null;
  const bookmarkActions = {
    inspect: ids => {setSelectedBookmarks(ids); showPanel('bookmarks');},
    addChannel: async bookmark => {
      if (!await performBookmarkAction(() => addBookmarkChannel(bookmark), 'Could not add channel')) showPanel('bookmarks');
    },
    remove: bookmark => performBookmarkAction(() => bookmarks.mutate('/' + encodeURIComponent(bookmark.id), 'DELETE'),
      'Could not delete bookmark'),
    busy: bookmarkBusy,
    error: bookmarkError,
    addChannelDisabled: bookmarkBusy || Boolean(bookmarkDraft?.saving) || channel.pending
      || !channel.state?.available || !channel.state.channels,
  };
  const tabs = [
    {id: 'output', label: 'Output'},
    {id: 'channel', label: 'Channel', disabled: !channel.state?.available},
    {id: 'bookmarks', label: 'Bookmarks'},
    ...(latest?.survey_available ? [{id: 'survey', label: 'Survey'}] : []),
  ];

  return (
    <main>
      <ReceiverControls
        latest={latest} disconnected={disconnected} antenna={antenna} gain={gain} averages={averages}
        canReset={!channel.pending && (channel.hasActive || band?.enabled || view !== null
          || latest?.survey_running || Boolean(focus.error))}
        resetRange={() => (channel.hasActive || band?.enabled) ? stopListening(true) : commitRange(null)}
        outputOpen={activeTab === 'output'} toggleOutput={() => togglePanel('output')} outputToggle={outputToggle}
        surveyAvailable={Boolean(latest?.survey_available)} surveyOpen={activeTab === 'survey'}
        toggleSurvey={() => togglePanel('survey')} surveyToggle={surveyToggle}
      />
      <div ref={workspace} className={'spectrum-workspace' + (activeTab ? ' sidebar-open' : '')}
        style={sidebarWidth == null ? undefined : {'--sidebar-width': `${sidebarWidth}px`}}>
      <SpectrumPanel
        latest={latest} shown={archiveActive ? archiveView?.frame : shown} view={frequencyView}
        frozen={frozen || archiveActive} reviewing={reviewing || archiveActive} displayHistory={displayHistory}
        archive={archive} openArchive={archiveBounds?.last == null ? null : () => {
          if (frozen) toggleFreeze();
          const time = frozen ? displayHistory.selected?.time : archiveBounds.last;
          setArchiveTime(clamp(time ?? archiveBounds.last, archiveBounds.first, archiveBounds.last));
        }} setArchiveHeight={setArchiveHeight} minimum={minimum}
        status={archiveActive ? 'Receiver archive' : connectionStatus(latest, frozen, disconnected)} toggleFreeze={toggleFreeze}
        captureBounds={captureBounds} viewOnly={viewOnly} toggleViewOnly={toggleViewOnly}
        previewRange={inspecting ? inspectRange : previewRange} commitRange={inspecting ? inspectRange : commitRange}
        cancelFocusDelay={inspecting ? () => {} : focus.cancelDelay} image={image}
        channel={!reviewing && !archiveActive && (channel.hasActive || activeTab === 'channel') ? {...channel, selectTab: id => {
          channel.selectTab(id);
          if (activeTab !== 'channel') showPanel('channel', false);
        }} : null}
        bandMonitor={disconnected ? null : band}
        bandTimeline={bandPlayback.timeline}
        playingBandClip={bandPlayback.playing}
        replayBandClip={clip => {
          bandPlayback.replay(clip);
          const added = channel.state?.channels?.find(item => item.settings.mode === AIRBAND_MODE);
          if (channel.state?.settings?.mode === AIRBAND_MODE || added) {
            channel.selectTab(added ? channelTabId(added.id) : PRIMARY_CHANNEL_TAB);
            showPanel('channel');
          } else {
            openOutput('airband');
          }
        }}
        channelTools={channel.state && {open: activeTab === 'channel', buttonRef: channelToggle,
          toggle: () => togglePanel('channel'), disabled: !channel.state.available,
          title: channel.state.available ? undefined : 'Install SciPy on the receiver to enable channels'}}
        bookmarks={bookmarksVisible ? bookmarks.bookmarks : null}
        bookmarkTools={{open: activeTab === 'bookmarks', toggle: () => togglePanel('bookmarks'), buttonRef: bookmarksToggle,
          select: () => {
            if (bookmarkDraft) {
              changeBookmarkDraft({selecting: true});
              showPanel('bookmarks');
            } else editBookmark(null, true);
          }}}
        bookmarkSelection={bookmarkSelection}
        bookmarkActions={bookmarkActions}
      />
        <SidebarDivider workspace={workspace} sidebar={sidebar} hidden={!activeTab} setWidth={setSidebarWidth} />
        <div id="receiver-sidebar" className="receiver-sidebar" ref={sidebar} hidden={!activeTab}>
          <SidebarTabs tabs={tabs} active={activeTab} select={id => showPanel(id, false)} />
          <SidebarTabPanel id="output" active={activeTab}>
            {outputVisited && <Suspense fallback={<p role="status">Loading output…</p>}>
              <OutputWorkspace open={activeTab === 'output'} close={closeSidebar} type={outputType} setType={setOutputType}
                listen={latest?.listen} band={band} playback={bandPlayback} disconnected={disconnected} />
            </Suspense>}
          </SidebarTabPanel>
          <SidebarTabPanel id="channel" active={activeTab}>
            {channel.state && <ChannelPanel receiver={channel} start={startChannel} stop={() => stopListening()}
              changeExtra={changeExtraChannel} closeTab={closeChannelTab} openOrbitPeer={openOrbitPeer} close={closeSidebar}
              band={band} demo={latest.demo} playback={bandPlayback} visible={activeTab === 'channel'}
              openOutput={openOutput} confirmSetting={confirmSetting} />}
          </SidebarTabPanel>
          <SidebarTabPanel id="bookmarks" active={activeTab}>
            {bookmarksOpened && <BookmarkPanel store={bookmarks} close={closeSidebar} draft={bookmarkDraft} changeDraft={changeBookmarkDraft}
              edit={editBookmark} cancelDraft={() => setBookmarkDraft(null)} actions={bookmarkActions}
              selectedIds={selectedBookmarks}
              showAll={() => setSelectedBookmarks(null)} />}
          </SidebarTabPanel>
          <SidebarTabPanel id="survey" active={activeTab}>
            {activeTab === 'survey' && <SurveyPanel close={closeSidebar} disabled={channel.hasActive || band?.enabled}
              openChannel={async id => addBookmarkChannel(await fetchBookmark(id, AbortSignal.timeout(5000)))} />}
          </SidebarTabPanel>
        </div>
      </div>
      <div className="dashboard-bottom">
        <BandPlayer playback={bandPlayback} />
        <footer>
          <p id="detail">{archiveActive ? (archiveBounds.error || (archiveBounds.dropped
            ? `${archiveBounds.dropped} archive sweeps missed during recording` : 'Full-band sweep · Power sampled across a scan'))
            : error || detailStatus({...sweep, shownView: frequencyView}, antenna, gain, averages, imageEnabled)}</p>
          <span className="visually-hidden" role="status">{error}</span>
          <p>Scroll to zoom · Drag to pan · Shift-drag to select a range</p>
          <p>dBFS axis · Drag to pan · Scroll to scale · Double-click to reset</p>
          <span id="frequency-keys" hidden>Plus and minus to zoom, left and right arrows to pan, Home for the {inspecting ? 'captured band' : 'full spectrum'}.</span>
          <span id="power-keys" hidden>Plus and minus to scale, up and down arrows to pan, Home to reset.</span>
        </footer>
      </div>
    </main>
  );
}
