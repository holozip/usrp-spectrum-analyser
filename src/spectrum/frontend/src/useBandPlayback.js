import {useEffect, useEffectEvent, useRef, useState} from 'react';
import {deleteBandTimeline, fetchBandTimeline} from './receiverApi.js';

// A few milliseconds of silent PCM let the Autoplay button grant playback
// permission to the same media element that will play completed clips.
const SILENCE = 'data:audio/wav;base64,UklGRkQAAABXQVZFZm10IBAAAAABAAEAQB8AAEAfAAABAAgAZGF0YSAAAACAgICAgICAgICAgICAgICAgICAgICAgICAgICAgA==';

function compareClips(a, b) {
  const order = a.sequence != null && b.sequence != null
    ? a.sequence - b.sequence : a.ended_at.localeCompare(b.ended_at);
  return order || a.id.localeCompare(b.id);
}

function adjacentClip(timeline, selected, direction) {
  if (!selected) return null;
  let nearest = null;
  for (const clip of timeline?.transmissions ?? []) {
    if (direction * compareClips(clip, selected) > 0
        && (!nearest || direction * compareClips(clip, nearest) < 0)) nearest = clip;
  }
  return nearest;
}

export function useBandPlayback(revision, archiveId) {
  const player = useRef(null);
  const session = useRef({timeline: null, queue: [], current: null, selected: null, auto: false, unlocking: false});
  const [timeline, setTimeline] = useState(null);
  const [loadError, setLoadError] = useState(false);
  const [audioError, setAudioError] = useState(null);
  const [autoplay, setAutoplay] = useState(false);
  const [queued, setQueued] = useState(0);
  const [selected, setSelected] = useState(null);
  const [playing, setPlaying] = useState(null);

  function stopAutoplay() {
    const state = session.current;
    state.auto = false;
    state.queue = [];
    if (state.current?.automatic || state.unlocking) {
      state.current = null;
      state.unlocking = false;
      player.current?.pause();
      setPlaying(null);
    }
    setAutoplay(false);
    setQueued(0);
  }

  function failed(task, error) {
    const state = session.current;
    if (state.current !== task || error?.name === 'AbortError') return;
    if (error?.name === 'NotAllowedError' && task.automatic) {
      stopAutoplay();
      setAudioError('Browser blocked autoplay. Select Autoplay to try again.');
      return;
    }
    state.current = null;
    setPlaying(null);
    setAudioError('Could not play this clip.');
    playNext();
  }

  function start(task) {
    const state = session.current;
    const audio = player.current;
    const url = '/api/band-monitor/audio/' + encodeURIComponent(task.clip.id) + '.wav'
      + (task.automatic ? '?normalize=1' : '');
    state.current = task;
    state.selected = task.clip;
    state.unlocking = false;
    setSelected(task.clip);
    setPlaying(null);
    setAudioError(null);
    if (audio.getAttribute('src') !== url) audio.src = url;
    audio.currentTime = task.offset ?? 0;
    void audio.play().catch(error => failed(task, error));
  }

  function playNext() {
    const state = session.current;
    const audio = player.current;
    if (!state.auto || !audio || state.current || state.unlocking || (!audio.paused && !audio.ended)) return;
    const next = state.queue.shift();
    if (next) {
      setQueued(state.queue.length);
      start(next);
    }
  }

  function replay(clip, {automatic = false, resume = true} = {}) {
    const state = session.current;
    const audio = player.current;
    state.queue = state.queue.filter(task => task.clip.id !== clip.id);
    if (resume && state.current?.automatic && state.current.clip.id !== clip.id && !audio.ended) {
      state.queue.unshift({...state.current, offset: audio.currentTime});
    }
    setQueued(state.queue.length);
    start({clip, automatic});
  }

  function previousClip() {
    const state = session.current;
    const clip = adjacentClip(state.timeline, state.selected, -1);
    if (clip) replay(clip, {automatic: state.auto});
  }

  function skipClip() {
    const state = session.current;
    const clip = adjacentClip(state.timeline, state.selected, 1);
    if (clip) {
      replay(clip, {automatic: state.auto, resume: false});
      return;
    }
    state.current = null;
    player.current.pause();
    setPlaying(null);
    setAudioError(null);
    playNext();
  }

  function toggleAutoplay() {
    const state = session.current;
    if (state.auto) {
      stopAutoplay();
      return;
    }
    const audio = player.current;
    state.auto = true;
    setAutoplay(true);
    setAudioError(null);
    if (!audio.getAttribute('src') || audio.getAttribute('src') === SILENCE) {
      state.unlocking = true;
      audio.src = SILENCE;
      void audio.play().catch(error => {
        if (!state.unlocking || error.name === 'AbortError') return;
        stopAutoplay();
        audio.removeAttribute('src');
        setAudioError('Browser blocked autoplay. Select Autoplay to try again.');
      });
    }
  }

  function ended() {
    const state = session.current;
    if (!player.current.ended) return;
    state.current = null;
    state.unlocking = false;
    setPlaying(null);
    playNext();
  }

  function discardPlayback() {
    const state = session.current;
    state.queue = [];
    state.current = null;
    state.selected = null;
    state.unlocking = false;
    const audio = player.current;
    if (audio?.hasAttribute('src')) {
      audio.pause();
      audio.removeAttribute('src');
      audio.load();
    }
    setSelected(null);
    setPlaying(null);
    setQueued(0);
    setAudioError(null);
  }

  function acceptTimeline(next) {
    const state = session.current;
    const previous = state.timeline;
    const sameArchive = previous && next.archive_id === previous.archive_id;
    if (sameArchive && next.archive_id && next.revision < previous.revision) return;
    const replaced = previous && (!sameArchive || next.revision < previous.revision);
    const cleared = sameArchive && next.cleared_revision !== previous.cleared_revision;
    state.timeline = next;
    setTimeline(next);
    setLoadError(false);
    if (replaced || cleared) discardPlayback();
    if (!state.auto || !previous || replaced) return;
    const retained = new Set(next.transmissions.map(clip => clip.id));
    const seen = new Set(previous.transmissions.map(clip => clip.id));
    const incoming = next.transmissions.filter(clip => clip.sequence == null
      ? !seen.has(clip.id) : clip.sequence > previous.revision);
    incoming.sort(compareClips);
    state.queue = state.queue.filter(task => retained.has(task.clip.id));
    state.queue.push(...incoming.map(clip => ({clip, automatic: true})));
    setQueued(state.queue.length);
    playNext();
  }

  const loadTimeline = useEffectEvent(acceptTimeline);

  async function clearTimeline() {
    acceptTimeline(await deleteBandTimeline());
  }

  useEffect(() => {
    if (revision == null) return;
    const controller = new AbortController();
    const {signal} = controller;
    let retry;
    async function load() {
      try {
        const result = await fetchBandTimeline(signal);
        if (!signal.aborted) loadTimeline(result);
      } catch {
        if (signal.aborted) return;
        setLoadError(true);
        retry = setTimeout(load, 1000);
      }
    }
    void load();
    return () => {
      controller.abort();
      clearTimeout(retry);
    };
  }, [revision, archiveId]);

  return {
    timeline, loadError, player, selected, playing, audioError, autoplay, queued, replay, toggleAutoplay, clearTimeline,
    previousClip, skipClip,
    canGoPrevious: Boolean(adjacentClip(timeline, selected, -1)),
    canSkip: Boolean(selected && (autoplay || playing || adjacentClip(timeline, selected, 1))),
    events: {
      onEnded: ended,
      onPlaying: () => setPlaying(session.current.unlocking ? null : session.current.selected),
      onPause: () => { if (player.current.paused) setPlaying(null); },
      onWaiting: () => setPlaying(null),
      onError: () => {
        const task = session.current.current;
        if (task && player.current.error) failed(task, player.current.error);
      },
    },
  };
}
