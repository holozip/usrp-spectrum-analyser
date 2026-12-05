import {useMemo, useRef, useState} from 'react';
import {PanelDivider} from './PanelDivider.jsx';
import {DisplayHistory} from './DisplayHistory.jsx';
import {ArchiveTimeline} from './ArchiveTimeline.jsx';
import {SpectrumPlot} from './SpectrumPlot.jsx';
import {Waterfall} from './Waterfall.jsx';
import {FULL_RANGE, sameRange, selectSpectrumData, spectrumReadout, visibleFrequencyRange} from './spectrumData.js';
import {useFrequencyGestures} from './useFrequencyGestures.js';

const NO_CHANNELS = [];

function SidebarToggle({name, label, icon, control}) {
  const {buttonRef, open, toggle, disabled, title} = control;
  return <button ref={buttonRef} id={name + '-toggle'} type="button" aria-expanded={open}
    aria-controls={name + '-tabpanel'} onClick={toggle} disabled={disabled} title={title}>
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d={icon} /></svg>
    <span>{label}</span>
  </button>;
}

function CaptureTools({toolsRef, peakHold, setPeakHold, rejected, frozen, canFreeze, toggleFreeze,
  reviewing, archive, viewOnly, toggleViewOnly, image, bookmarkTools, channelTools}) {
  return (
    <div className="capture-tools" id="capture-tools" ref={toolsRef} role="group" aria-label="Capture tools">
      <div className="sidebar-tools" role="group" aria-label="Side panels">
        <SidebarToggle name="bookmarks" label="Bookmarks" icon="M6 21V3h13l-3 5 3 5H6" control={bookmarkTools} />
        {channelTools && <SidebarToggle name="channel" label="Channel" control={channelTools}
          icon="M8 4H5v16h3m8-16h3v16h-3m-4-13v10" />}
      </div>
      <button type="button" onClick={bookmarkTools.select}>Bookmark signal</button>
      <button
        id="peak-hold" type="button" aria-pressed={peakHold} disabled={rejected} hidden={Boolean(archive)}
        title={rejected ? 'Peak hold is available on raw traces' : 'Peak hold'}
        onClick={() => setPeakHold(!peakHold)}
      >
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 19h18M4 16l4-3 4-4 3 4 5-3M10 5h5" /></svg>
        <span>Peak hold</span>
      </button>
      {!archive && <button
        id="freeze" type="button" aria-pressed={frozen} aria-label="Freeze trace" disabled={!canFreeze}
        title={frozen ? 'Return to the live display' : 'Pause the spectrum and waterfall'} onClick={toggleFreeze}
      >
        <svg className="freeze-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5v14m6-14v14" /></svg>
        <svg className="resume-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 5l10 7-10 7z" /></svg>
        <span id="freeze-label">{frozen ? 'Go live' : 'Freeze'}</span>
      </button>}
      {!reviewing && <button type="button" aria-pressed={viewOnly} disabled={!canFreeze}
        title="Zoom within the captured band without retuning the receiver" onClick={toggleViewOnly}>View only</button>}
      <button
        id="image-reject" type="button" aria-pressed={image.enabled} disabled={image.pending}
        hidden={Boolean(archive) || !image.available} title="Compare the normal sweep with ±5 MHz tuning shifts"
        onClick={image.toggle}
      >
        Image reject
      </button>
    </div>
  );
}

export function SpectrumPanel({
  latest, shown, view, frozen, reviewing, displayHistory, toggleFreeze, status, previewRange, commitRange, cancelFocusDelay, image,
  captureBounds, viewOnly, toggleViewOnly, archive, openArchive, setArchiveHeight, minimum,
  bookmarks, bookmarkTools, bookmarkActions, bookmarkSelection, channel, channelTools, bandMonitor,
  bandTimeline, playingBandClip, replayBandClip,
}) {
  const panel = useRef(null);
  const plotWindow = useRef(null);
  const tools = useRef(null);
  const [share, setShare] = useState(null);
  const [peakHold, setPeakHold] = useState(true);
  const [source, setSource] = useState('rejected');
  const channels = channel?.channels ?? NO_CHANNELS;
  const gestures = useFrequencyGestures({view, shown, limits: captureBounds ?? FULL_RANGE, minimum,
    fixedSpans: captureBounds ? undefined : latest?.fixed_tuning_spans_hz,
    previewRange, commitRange, cancelFocusDelay, tuneAt: captureBounds ? undefined : channel?.tuneAt});
  const waitingForImage = !shown?.imageSet && !frozen && !shown?.continuous && image.enabled;
  const data = useMemo(() => selectSpectrumData(shown, view, source, waitingForImage, peakHold),
    [shown, view, source, waitingForImage, peakHold]);
  const [bandStart, bandEnd] = (!reviewing && bandMonitor?.enabled && bandMonitor.range_hz) || [];
  const bandStatus = bandMonitor?.error ? 'Capture unavailable' : !bandMonitor?.receiving ? 'Waiting for capture'
    : bandMonitor.calibrating ? 'Calibrating' : null;
  const monitored = useMemo(() => {
    const visible = visibleFrequencyRange(bandStart, bandEnd, data.low, data.high);
    return visible && {visible, start: bandStart, end: bandEnd, startVisible: bandStart >= data.low,
      endVisible: bandEnd <= data.high, status: bandStatus};
  }, [bandStart, bandEnd, bandStatus, data.low, data.high]);

  function toggleImage() {
    if (!image.enabled) setSource('rejected');
    image.toggle();
  }

  return (
    <section
      id="spectrum-panel" aria-label="Spectrum plot" ref={panel}
      style={share == null ? undefined : {'--spectrum-share': share + 'fr', '--waterfall-share': (1 - share) + 'fr'}}
    >
      <div className="bar">
        <span id="state" role="status">{status}</span>
        <span id="peak-key" hidden={!data.peaks}>Recent peaks</span>
        <select
          id="trace-source" aria-label="Trace and waterfall source" hidden={!shown?.imageSet}
          value={source} onChange={event => setSource(event.currentTarget.value)}
        >
          <option value="rejected">Image rejected</option>
          <option value="A">Raw A</option>
          <option value="B">Raw B</option>
          <option value="C">Raw C</option>
        </select>
        {captureBounds && <button className="captured-band" type="button" title="Show the entire captured frequency band"
          disabled={sameRange(view ?? FULL_RANGE, captureBounds)} onClick={() => commitRange(null)}>Captured band</button>}
        <span id="reading">{spectrumReadout(data, view ?? captureBounds, gestures.cursor)}</span>
      </div>
      <progress id="progress" max={1} value={latest?.progress ?? 0} aria-label="Current sweep progress" />
      {archive ? <ArchiveTimeline {...archive} /> : <DisplayHistory history={displayHistory} frozen={frozen} openArchive={openArchive} />}
      <div id="capture-window" ref={plotWindow}>
        <CaptureTools
          toolsRef={tools} peakHold={peakHold} setPeakHold={setPeakHold} rejected={data.rejected}
          frozen={frozen} canFreeze={Boolean(displayHistory.newest)} toggleFreeze={toggleFreeze}
          reviewing={reviewing} archive={archive} viewOnly={viewOnly} toggleViewOnly={toggleViewOnly}
          image={{...image, toggle: toggleImage}} bookmarkTools={bookmarkTools}
          channelTools={channelTools}
        />
        <SpectrumPlot toolsRef={tools} data={data} view={view} gestures={gestures}
          bookmarks={bookmarks} bookmarkActions={bookmarkActions} bookmarkSelection={bookmarkSelection}
          channel={channels} tuning={bookmarkSelection ? null : channel} monitored={monitored} bandTimeline={bandTimeline}
          activeBandFrequencies={bandMonitor?.active_frequencies_hz} playingBandClip={playingBandClip}
          replayBandClip={replayBandClip} />
      </div>
      <PanelDivider panel={panel} plotWindow={plotWindow} setShare={setShare} />
      <Waterfall shown={shown} data={data} view={view} frozen={frozen} reviewing={reviewing}
        viewOnly={viewOnly} archive={archive} setArchiveHeight={setArchiveHeight}
        waitingForChannel={!frozen && shown?.listen?.revision !== latest?.listen?.revision}
        displayHistory={displayHistory} gestures={gestures}
        channel={channels} tuning={bookmarkSelection ? null : channel} monitored={monitored} />
    </section>
  );
}
