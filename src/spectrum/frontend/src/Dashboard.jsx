import {lazy, Suspense, useEffect, useEffectEvent, useRef, useState} from 'react';
import {BookmarkPanel} from './BookmarkPanel.jsx';
import {antennaLabel, ReceiverControls} from './ReceiverControls.jsx';
import {useReceiverSetting} from './useReceiverSetting.js';
import {SpectrumPanel} from './SpectrumPanel.jsx';
import {FULL_RANGE, sameRange} from './spectrumData.js';
import {useFocusRequest} from './useFocusRequest.js';
import {useSweep} from './useSweep.js';
import {useBookmarks} from './useBookmarks.js';
import {observeBookmarkNavigation} from './bookmarkNavigation.js';
import {newBookmarkDraft} from './bookmarkSelection.js';
import {ChannelPanel} from './ChannelPanel.jsx';
import {BandMonitorPanel} from './BandMonitorPanel.jsx';
import {bookmarkChannelSetting} from './channelSettings.js';
import {writeBandMonitor} from './receiverApi.js';
import {useChannelReceiver} from './useChannelReceiver.js';
import {useBandPlayback} from './useBandPlayback.js';
import {SidebarDivider, savedSidebarWidth} from './SidebarDivider.jsx';
import {SidebarTabs, SidebarTabPanel} from './SidebarTabs.jsx';

const OutputWorkspace = lazy(() => import('./OutputWorkspace.jsx'));

function BandPlayer({playback}) {
  const {player, selected, audioError, events} = playback;
  return <div className="band-player" role="group" aria-label="Airband playback" hidden={!selected && !audioError}>
    {selected && <span>Airband recording · Channel {(selected.channel_hz / 1e6).toFixed(3)}</span>}
    <audio ref={player} controls preload="none" hidden={!selected} aria-label="Recorded transmission" {...events} />
    {audioError && <p role="alert">{audioError}</p>}
  </div>;
}

function connectionStatus(latest, frozen, disconnected) {
  if (disconnected) return 'Disconnected · Retrying';
  if (!latest) return 'Connecting';
  const mode = latest.demo ? 'Demo' : latest.fpga ? 'B210 FPGA' : 'B210';
  if (latest.error) return mode + ' · Retrying';
  if (frozen) return mode + ' · Trace frozen';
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

function detailStatus({latest, shown, frozen, view}, antenna, gain, averages, imageEnabled) {
  if (!latest) return 'Each trace combines sequential receiver captures.';
  if (antenna.pendingValue !== null || (latest.requested_antenna && latest.antenna !== latest.requested_antenna)) {
    return 'Switching RX antenna…';
  }
  if (gain.pendingValue !== null || (!latest.demo && latest.gain != null
      && latest.gain !== Math.trunc(latest.requested_gain))) return 'Applying RX gain…';
  if (latest.number && !frozen && !latest.listen?.settings && !latest.band_monitor?.enabled
      && !sameRange(latest.capture_focus, view)) {
    return 'Updating frequency range…';
  }
  if (averages.pendingValue !== null || (latest.fft_averages != null
      && latest.fft_averages !== latest.requested_averages)) return 'Applying FFT averages…';

  let image = '';
  if (imageEnabled && latest.continuous) image = ' · Image rejection available in swept views';
  else if (imageEnabled && !shown?.imageSet) image = ' · Waiting for three sweeps';
  else if (shown?.imageSet) image = ' · One result per three sweeps';
  return captureDescription(shown, view) + image;
}

export default function Dashboard() {
  // Before the first local gesture, use the focus the Python receiver reports on connection.
  const [localView, previewRange] = useState(undefined);
  const sweep = useSweep(localView);
  const {latest, shown, view, frozen, disconnected, toggleFreeze, confirmSetting} = sweep;
  const band = latest?.band_monitor;
  const bandPlayback = useBandPlayback(band?.revision, band?.archive_id);
  const channel = useChannelReceiver(latest?.listen, confirmSetting, view, band?.enabled ? band.range_hz : latest?.focus);
  const focus = useFocusRequest();
  const [panelChoice, setPanelChoice] = useState(undefined);
  const [sidebarWidth, setSidebarWidth] = useState(savedSidebarWidth);
  const [bookmarksOpened, setBookmarksOpened] = useState(false);
  const [outputVisited, setOutputVisited] = useState(false);
  const [outputType, setOutputType] = useState('all');
  const [selectedBookmarks, setSelectedBookmarks] = useState(null);
  const [bookmarkDraft, setBookmarkDraft] = useState(null);
  const [bookmarkBusy, setBookmarkBusy] = useState(false);
  const [bookmarkError, setBookmarkError] = useState(null);
  const activeTab = panelChoice === undefined && channel.active ? 'channel' : panelChoice ?? null;
  const bookmarksVisible = Boolean(activeTab) && bookmarksOpened;
  const bookmarks = useBookmarks(bookmarksVisible);
  const navigationRevision = useRef(undefined);
  const localNavigation = useRef(0);
  const bookmarksToggle = useRef(null);
  const channelToggle = useRef(null);
  const bandToggle = useRef(null);
  const outputToggle = useRef(null);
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

  async function configureBand(enabled) {
    const started = ++localNavigation.current;
    await focus.settle();
    const result = await writeBandMonitor(enabled ? {preset: band.preset} : null);
    confirmSetting('band_monitor', result);
    confirmSetting('focus', result.survey_focus);
    if (enabled && started === localNavigation.current) previewRange(result.survey_focus);
  }

  function listenToBookmark(bookmark) {
    showPanel('channel');
    void channel.configure(bookmarkChannelSetting(bookmark), true);
  }

  async function tuneBookmark(bookmark) {
    channel.cancelEdits();
    const started = localNavigation.current;
    await focus.settle();
    // A later local gesture wins, including at the receiver: do not send a
    // superseded recall merely because an older focus request finally settled.
    if (started !== localNavigation.current) return;
    const sentRevision = navigationRevision.current;
    const span = view ? view[1] - view[0] : Infinity;
    const result = await bookmarks.mutate('/' + encodeURIComponent(bookmark.id) + '/tune', 'POST',
      bookmark.bandwidth_hz != null ? {} : {span_hz: span <= 56e6 ? span : 2e6});
    // A newer observed recall can supersede this response, but a counter that
    // reset while reconnecting must not make a successful new recall obsolete.
    if (navigationRevision.current !== sentRevision && result.navigation_revision < navigationRevision.current) return;
    navigationRevision.current = result.navigation_revision;
    // Prevent an older sweep GET undoing this confirmed recall.
    confirmSetting('navigation_revision', result.navigation_revision);
    confirmSetting('focus', result.focus);
    if (result.channel) confirmSetting('bookmark_channel', result.channel);
    if (result.listen) confirmSetting('listen', result.listen);
    if (started === localNavigation.current) {
      previewRange(result.focus);
      if (result.channel && result.listen?.available) {
        channel.selectBookmark(result.channel, result.listen.revision);
        showPanel('channel');
      }
    }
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
    const shortcuts = {bookmarks: bookmarksToggle, channel: channelToggle, 'band-monitor': bandToggle, output: outputToggle};
    shortcuts[activeTab]?.current?.focus();
  }

  function togglePanel(id) {
    if (activeTab === id) closeSidebar();
    else showPanel(id);
  }

  function editBookmark(bookmark = null, selecting = false) {
    const range = view ?? FULL_RANGE;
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
    tune: bookmark => performBookmarkAction(() => tuneBookmark(bookmark), 'Could not tune to bookmark'),
    remove: bookmark => performBookmarkAction(() => bookmarks.mutate('/' + encodeURIComponent(bookmark.id), 'DELETE'),
      'Could not delete bookmark'),
    busy: bookmarkBusy,
    error: bookmarkError,
    tuneDisabled: bookmarkBusy || Boolean(bookmarkDraft?.saving) || channel.pending,
  };
  const tabs = [
    {id: 'output', label: 'Output'},
    {id: 'channel', label: 'Channel', disabled: !channel.state?.available},
    {id: 'band-monitor', label: 'Band Monitor', disabled: !band},
    {id: 'bookmarks', label: 'Bookmarks'},
  ];

  return (
    <main>
      <ReceiverControls
        latest={latest} disconnected={disconnected} antenna={antenna} gain={gain} averages={averages}
        canReset={!channel.pending && (channel.active || view !== null || Boolean(focus.error))}
        resetRange={() => channel.active ? stopListening(true) : commitRange(null)}
        outputOpen={activeTab === 'output'} toggleOutput={() => togglePanel('output')} outputToggle={outputToggle}
      />
      <div ref={workspace} className={'spectrum-workspace' + (activeTab ? ' sidebar-open' : '')}
        style={sidebarWidth == null ? undefined : {'--sidebar-width': `${sidebarWidth}px`}}>
      <SpectrumPanel
        latest={latest} shown={shown} view={view} frozen={frozen} status={connectionStatus(latest, frozen, disconnected)}
        toggleFreeze={toggleFreeze} previewRange={previewRange} commitRange={commitRange}
        cancelFocusDelay={focus.cancelDelay} image={image}
        channel={channel.active || activeTab === 'channel' ? channel : null}
        bandMonitor={disconnected ? null : band}
        bandTimeline={bandPlayback.timeline}
        playingBandClip={bandPlayback.playing}
        replayBandClip={clip => {
          bandPlayback.replay(clip);
          showPanel('band-monitor');
        }}
        channelTools={channel.state && {open: activeTab === 'channel', buttonRef: channelToggle,
          toggle: () => togglePanel('channel'), disabled: !channel.state.available,
          title: channel.state.available ? undefined : 'Install SciPy on the receiver to enable channels'}}
        bandTools={band && {open: activeTab === 'band-monitor', buttonRef: bandToggle,
          toggle: () => togglePanel('band-monitor')}}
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
            {channel.state && <ChannelPanel receiver={channel} stop={() => stopListening()} close={closeSidebar} openOutput={openOutput} />}
          </SidebarTabPanel>
          <SidebarTabPanel id="band-monitor" active={activeTab}>
            {band && <BandMonitorPanel state={band} demo={latest.demo} configure={configureBand}
              close={closeSidebar} playback={bandPlayback} openOutput={openOutput} />}
          </SidebarTabPanel>
          <SidebarTabPanel id="bookmarks" active={activeTab}>
            {bookmarksOpened && <BookmarkPanel store={bookmarks} close={closeSidebar} draft={bookmarkDraft} changeDraft={changeBookmarkDraft}
              edit={editBookmark} cancelDraft={() => setBookmarkDraft(null)} actions={bookmarkActions}
              listen={channel.state?.available ? listenToBookmark : null} selectedIds={selectedBookmarks}
              showAll={() => setSelectedBookmarks(null)} />}
          </SidebarTabPanel>
        </div>
      </div>
      <div className="dashboard-bottom">
        <BandPlayer playback={bandPlayback} />
        <footer>
          <p id="detail">{error || detailStatus(sweep, antenna, gain, averages, imageEnabled)}</p>
          <span className="visually-hidden" role="status">{error}</span>
          <p>Scroll to zoom · Drag to pan · Shift-drag to select a range</p>
          <p>dBFS axis · Drag to pan · Scroll to scale · Double-click to reset</p>
          <span id="frequency-keys" hidden>Plus and minus to zoom, left and right arrows to pan, Home for full spectrum.</span>
          <span id="power-keys" hidden>Plus and minus to scale, up and down arrows to pan, Home to reset.</span>
        </footer>
      </div>
    </main>
  );
}
