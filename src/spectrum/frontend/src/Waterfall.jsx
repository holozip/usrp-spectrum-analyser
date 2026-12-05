import {useLayoutEffect, useRef, useState} from 'react';
import {useChartWheel, verticalWheelPixels, watchPixelRatio} from './chartEvents.js';
import {clamp, channelPassbands, sameRange} from './spectrumData.js';
import {createWaterfallCanvas} from './waterfallCanvas.js';
import {ChannelMarkers} from './ChannelMarkers.jsx';

const MIN_COLOR = -160;
const MAX_COLOR = 0;
const COLOR_SPAN = MAX_COLOR - MIN_COLOR;
const AUTO_HEADROOM = 3;
const MIN_AUTO_SPAN = 12;

function ColorRange({limits, setLimits, autoRange, toggleAutoRange, canAutoRange}) {
  const track = useRef(null);
  const lowerInput = useRef(null);
  const upperInput = useRef(null);
  const [low, high] = limits;
  const label = value => String(value).replace('-', '−');

  function setLimit(lower, value) {
    setLimits(lower ? [Math.min(value, high - 1), high] : [low, Math.max(value, low + 1)]);
  }

  function handleTrackClick(event) {
    if (event.target !== event.currentTarget) return;
    const bounds = track.current.getBoundingClientRect();
    const fraction = clamp((event.clientX - bounds.left) / bounds.width, 0, 1);
    const value = Math.round(MIN_COLOR + fraction * COLOR_SPAN);
    const lower = value < (low + high) / 2;
    (lower ? lowerInput : upperInput).current.focus();
    setLimit(lower, value);
  }

  return (
    <div className="waterfall-scale" role="group" aria-label="Waterfall color range">
      <output id="waterfall-low-value" htmlFor="waterfall-low" aria-live="off">{label(low)}</output>
      <div className="waterfall-range" onClick={handleTrackClick}>
        <span
          className="waterfall-range-track"
          ref={track}
          aria-hidden="true"
          style={{
            '--start-space': 100 * (low - MIN_COLOR) / COLOR_SPAN + '%',
            '--end-space': 100 * (MAX_COLOR - high) / COLOR_SPAN + '%',
          }}
        />
        <input
          id="waterfall-low" ref={lowerInput} type="range" min={MIN_COLOR} max={MAX_COLOR} value={low}
          aria-label="Waterfall lower level" aria-valuetext={label(low) + ' dBFS'} aria-valuemax={high - 1}
          onChange={event => setLimit(true, event.currentTarget.valueAsNumber)}
        />
        <input
          id="waterfall-high" ref={upperInput} type="range" min={MIN_COLOR} max={MAX_COLOR} value={high}
          aria-label="Waterfall upper level" aria-valuetext={label(high) + ' dBFS'} aria-valuemin={low + 1}
          onChange={event => setLimit(false, event.currentTarget.valueAsNumber)}
        />
      </div>
      <span><output id="waterfall-high-value" htmlFor="waterfall-high" aria-live="off">{label(high)}</output> dBFS</span>
      <button type="button" onClick={toggleAutoRange} aria-pressed={autoRange} disabled={!canAutoRange && !autoRange}
        title="Fit color limits to the noise floor and strongest peak after zooming or retuning">Auto range</button>
    </div>
  );
}

export function Waterfall({shown, data, view, frozen, reviewing, viewOnly, archive, setArchiveHeight, waitingForChannel, displayHistory,
  gestures, channel, tuning, monitored}) {
  const canvas = useRef(null);
  const rows = useRef(null);
  const renderer = useRef(null);
  const fittedRange = useRef(null);
  const [limits, setLimits] = useState([-115, -35]);
  const [autoRange, setAutoRange] = useState(false);
  const [canAutoRange, setCanAutoRange] = useState(false);
  const [size, setSize] = useState({width: 0, height: 0});
  const [low, high] = limits;
  const passbands = channelPassbands(channel, data.low, data.high);
  const {get, load, oldest, selected, visible} = displayHistory;
  const step = archive?.step ?? displayHistory.step;
  const archiveMode = Boolean(archive);
  const raster = archive?.waterfall;
  // Band Monitor pins acquisition while the user moves the displayed window.
  const captureFocus = monitored && shown?.continuous ? [monitored.start, monitored.end] : view;
  const captureId = data.values.length && (frozen || viewOnly || sameRange(shown?.capture_focus, captureFocus))
    ? selected?.id : undefined;
  const oldestId = oldest?.id;
  const rangeKey = [data.low, data.high, data.dataLow, data.dataHigh, data.leg, reviewing,
    ...channel.map(settings => settings.frequency_hz)].join('/');

  useLayoutEffect(() => {
    const container = rows.current;
    const drawing = createWaterfallCanvas(canvas.current, container, setCanAutoRange);
    renderer.current = drawing;
    function resize() {
      drawing.resize();
      setArchiveHeight?.(Math.min(1024, canvas.current.height));
      const {clientWidth: width, clientHeight: height} = container;
      setSize(previous => previous.width === width && previous.height === height ? previous : {width, height});
    }
    resize();
    const observer = new ResizeObserver(resize);
    observer.observe(container);
    const stopWatching = watchPixelRatio(resize);
    return () => {
      observer.disconnect();
      stopWatching();
      drawing.stopPainting();
      renderer.current = null;
    };
  }, [setArchiveHeight]);

  useLayoutEffect(() => {
    renderer.current.setLimits(low, high);
  }, [low, high, setArchiveHeight]);

  useLayoutEffect(() => {
    const drawing = renderer.current;
    const entry = reviewing ? visible : get(captureId);
    const trace = shown?.imageSet?.[data.leg] ?? shown;
    const levels = reviewing ? null : trace?.waterfallLevels ?? trace?.levels;
    const receivedSignal = archiveMode ? drawing.showArchive(raster, data.low, data.high)
      : drawing.showCapture(entry, get, load, oldestId, data, reviewing, levels);
    if (!autoRange) {
      fittedRange.current = null;
      return;
    }

    // Fit the existing row when enabled, then wait for a valid new row after each change.
    if (fittedRange.current === rangeKey || (fittedRange.current !== null && (!receivedSignal || waitingForChannel))) return;
    const signal = drawing.signalLevels();
    if (!signal) return;
    const {noiseFloor, peak} = signal;
    const bottom = clamp(Math.floor(noiseFloor - AUTO_HEADROOM), MIN_COLOR, MAX_COLOR - MIN_AUTO_SPAN);
    const top = clamp(Math.ceil(peak + AUTO_HEADROOM), bottom + MIN_AUTO_SPAN, MAX_COLOR);
    setLimits([bottom, top]);
    fittedRange.current = rangeKey;
  }, [visible, captureId, get, load, oldestId, data, shown, frozen, reviewing, archiveMode, raster,
    autoRange, rangeKey, waitingForChannel, setArchiveHeight]);

  function setManualLimits(nextLimits) {
    setAutoRange(false);
    setLimits(nextLimits);
  }

  useChartWheel(canvas, event => {
    const delta = verticalWheelPixels(event);
    if (frozen && !event.ctrlKey && delta && Math.abs(event.deltaY) >= Math.abs(event.deltaX)) {
      event.preventDefault();
      step(-Math.sign(delta) * Math.max(1, Math.round(Math.abs(delta) / 24)));
    } else {
      gestures.wheel(event, false);
    }
  });
  const canvasGestures = gestures.surfaceHandlers('waterfall');

  return (
    <div id="waterfall-panel">
      <div id="waterfall-label">
        <span title={frozen ? 'Scroll to move through history. Hold Ctrl while scrolling to zoom.'
          : shown?.waterfall_peaks ? 'Each row shows the strongest power measured between updates' : undefined}>
          {frozen ? 'Waterfall · selected time at top' : 'Waterfall · newest at top'}
        </span>
        <ColorRange limits={limits} setLimits={setManualLimits} autoRange={autoRange}
          toggleAutoRange={() => setAutoRange(!autoRange)} canAutoRange={canAutoRange} />
      </div>
      <div id="waterfall-rows" ref={rows}>
        <canvas
          id="waterfall" ref={canvas} width={1024} height={160} role="img" tabIndex={0}
          aria-label="History of received power across the frequencies shown in the spectrum plot"
          aria-describedby={['frequency-keys', monitored && 'band-monitor-range-label', frozen && 'waterfall-history-keys']
            .filter(Boolean).join(' ')}
          {...canvasGestures}
          onKeyDown={event => {
            if (frozen && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
              event.preventDefault();
              step(event.key === 'ArrowDown' ? -1 : 1);
            } else {
              canvasGestures.onKeyDown(event);
            }
          }}
        />
        <span id="waterfall-history-keys" hidden>Down arrow for an older capture, up arrow for a newer capture.</span>
        {monitored && <div className="band-monitor-waterfall-range" aria-hidden="true"
          data-start-edge={monitored.startVisible} data-end-edge={monitored.endVisible} data-pending={Boolean(monitored.status)}
          style={{left: `${100 * monitored.visible[0]}%`, width: `${100 * (monitored.visible[1] - monitored.visible[0])}%`}} />}
        {passbands.map(([left, right, center]) => <div key={`${left}:${right}:${center}`} className="channel-waterfall-passband" aria-hidden="true"
          style={{left: `${100 * left}%`, width: `${100 * (right - left)}%`}} />)}
        <ChannelMarkers channel={tuning} data={data} surface="Waterfall" width={size.width} height={size.height - 4} />
      </div>
    </div>
  );
}
