import {useEffect, useEffectEvent, useMemo, useReducer, useRef, useState} from 'react';
import {fetchDetail, fetchSweep} from './receiverApi.js';
import {clamp, keepImageSet, sameRange} from './spectrumData.js';
import {createSweepHistory, restoreCapture} from './sweepHistory.js';
import {createSpectrumDetailDecoder} from './spectrumDetailDecoder.js';

const initialState = {
  latest: null,
  displayable: null,
  entry: null,
  oldest: null,
  memoryOnly: false,
  paused: null,
  initialFocus: null,
  disconnected: false,
};

function updateHistoryBounds(state, {entry, oldest, memoryOnly}) {
  const paused = state.paused && oldest && state.paused.entry.id < oldest.id ? {entry: oldest} : state.paused;
  return {entry, oldest, memoryOnly, paused};
}

function updateSweep(state, action) {
  switch (action.type) {
    case 'frame': {
      const latest = {...action.frame};
      for (const field of action.preserve) latest[field] = state.latest[field];
      const recorded = action.recorded ? updateHistoryBounds(state, action.recorded) : null;
      return {...state, ...recorded, latest, disconnected: false,
        initialFocus: state.latest ? state.initialFocus : latest.focus ?? null,
        displayable: recorded ? action.frame : state.displayable};
    }
    case 'historyBounds':
      return {...state, ...updateHistoryBounds(state, action.bounds)};
    case 'setting':
      return {...state, latest: {...state.latest, [action.field]: action.value}};
    case 'freeze':
      if (state.paused) return {...state, paused: null};
      return state.entry ? {...state, paused: {entry: state.entry, frame: state.displayable}} : state;
    case 'seek':
      return {...state, paused: {entry: action.entry.id < state.oldest.id ? state.oldest : action.entry}};
    case 'disconnect':
      return {...state, disconnected: true};
    default:
      return state;
  }
}

export function useSweep(localView, liveDetail = true) {
  const [state, dispatch] = useReducer(updateSweep, initialState);
  const [history] = useState(createSweepHistory);
  const writes = useRef({});
  const view = localView === undefined ? state.initialFocus : localView;
  const {paused} = state;
  const frozen = Boolean(paused);
  const reviewing = frozen && !paused.frame;
  const archived = reviewing ? paused.entry : null;
  const [loaded, setLoaded] = useState(null);
  const visible = reviewing ? loaded : null;
  const restored = useMemo(() => visible && restoreCapture(visible), [visible]);
  const shown = reviewing ? restored : paused?.frame ?? state.displayable;
  const shownView = reviewing ? visible?.view ?? null : view;

  useEffect(() => {
    if (!archived) return;
    const controller = new AbortController();
    const {signal} = controller;
    const cached = history.get(archived.id);
    if (cached) {
      setLoaded(cached);
      return;
    }
    const animation = requestAnimationFrame(async () => {
      const entry = await history.load(archived.id, signal);
      if (entry && !signal.aborted) setLoaded(entry);
    });
    return () => {
      controller.abort();
      cancelAnimationFrame(animation);
    };
  }, [archived, history]);

  useEffect(() => {
    const unsubscribe = history.onFallback(bounds => dispatch({type: 'historyBounds', bounds}));
    function close(event) {
      if (!event.persisted) history.close();
    }
    window.addEventListener('pagehide', close);
    return () => {
      unsubscribe();
      window.removeEventListener('pagehide', close);
    };
  }, [history]);

  const pollDelay = useEffectEvent(() => {
    if (!liveDetail) return 350;
    if ((view || state.latest?.listen?.settings || state.latest?.listen?.channels?.length
      || state.latest?.band_monitor?.enabled)) {
      return clamp((state.latest?.seconds || 0.08) * 500, 40, 350);
    }
    return 350;
  });

  const captureLiveDetail = useEffectEvent(() => liveDetail);

  const displayViewFor = useEffectEvent(frame => {
    const displayView = state.latest ? view : frame.focus ?? null;
    const band = frame.band_monitor;
    return sameRange(frame.capture_focus, displayView) || (band?.enabled && frame.continuous
      && sameRange(frame.capture_focus, band.range_hz)) ? displayView : frame.capture_focus ?? null;
  });

  useEffect(() => {
    const controller = new AbortController();
    const {signal} = controller;
    const decoder = createSpectrumDetailDecoder();
    let timer;
    let detailNumber;
    let details;
    let completeSet;
    let recordedNumber;

    async function poll() {
      // A GET that started before a POST completed must not undo its confirmed value.
      const previousWrites = {...writes.current};
      try {
        const metadata = await fetchSweep(signal);
        let frame = metadata;
        if (captureLiveDetail() && metadata.number && !keepImageSet(metadata, completeSet)) {
          if (metadata.number !== detailNumber) {
            const loaded = await fetchDetail(metadata, signal, detailNumber, decoder.decode);
            if (!loaded) return;
            detailNumber = metadata.number;
            details = loaded;
          }
          frame = {...metadata, ...details};
          completeSet = frame.imageSet ? frame : null;
        }
        if (!signal.aborted) {
          let recorded;
          if (!frame.number) recordedNumber = undefined;
          if (frame.levels && frame.number !== recordedNumber) {
            recorded = history.append(frame, displayViewFor(frame));
            recordedNumber = frame.number;
          }
          const preserve = Object.keys(writes.current).filter(field => writes.current[field] !== previousWrites[field]);
          dispatch({type: 'frame', frame, preserve, recorded});
        }
      } catch {
        detailNumber = undefined;
        details = undefined;
        completeSet = undefined;
        if (!signal.aborted) dispatch({type: 'disconnect'});
      } finally {
        if (!signal.aborted) timer = setTimeout(poll, pollDelay());
      }
    }

    poll();
    return () => {
      controller.abort();
      decoder.close();
      clearTimeout(timer);
    };
  }, [history]);

  function confirmSetting(field, value) {
    writes.current[field] = (writes.current[field] ?? 0) + 1;
    dispatch({type: 'setting', field, value});
  }

  const selected = paused?.entry ?? state.entry;

  function seek(entry) {
    if (!entry || (frozen && entry === selected)) return;
    const cached = history.get(entry.id);
    if (cached) setLoaded(cached);
    dispatch({type: 'seek', entry});
  }

  return {
    latest: state.latest,
    shown,
    shownView,
    view,
    frozen,
    reviewing,
    disconnected: state.disconnected,
    toggleFreeze: () => {
      setLoaded(null);
      dispatch({type: 'freeze'});
    },
    displayHistory: {
      get: history.get, load: history.load, oldest: state.oldest, newest: state.entry, selected,
      visible, loading: reviewing && visible?.id !== archived.id, memoryOnly: state.memoryOnly,
      seekTime: elapsed => {
        if (state.oldest) seek(history.nearest(elapsed, state.oldest.id, state.entry.id));
      },
      step: offset => {
        if (!selected) return;
        const id = clamp(selected.id + offset, state.oldest.id, state.entry.id);
        if (id !== selected.id) seek(history.at(id));
      },
    },
    confirmSetting,
  };
}
