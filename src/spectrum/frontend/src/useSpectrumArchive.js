import {useEffect, useRef, useState} from 'react';

const POWER_OFFSET = 201;
const ARCHIVE_REQUEST_INTERVAL = 65;
const ARCHIVE_CACHE_BYTES = 4 * 1024 * 1024;
const ARCHIVE_CACHE_MS = 15_000;

export function useArchiveBounds(enabled) {
  const [bounds, setBounds] = useState(null);
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const {signal} = controller;
    let timer;
    async function update() {
      try {
        const response = await fetch('/api/spectrum-archive', {signal});
        if (response.ok) {
          const next = await response.json();
          if (!signal.aborted) setBounds(next);
        }
      } catch {
        // Retain the last known bounds during a short disconnect.
      }
      if (!signal.aborted) timer = setTimeout(update, 3000);
    }
    void update();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [enabled]);
  return enabled ? bounds : null;
}

export function useArchiveView(time, low, high, rows) {
  const [result, setResult] = useState(null);
  const [failed, setFailed] = useState(null);
  const cache = useRef({views: new Map(), bytes: 0});
  const lastRequest = useRef(-Infinity);
  const key = `${time}/${low}/${high}/${rows}`;
  useEffect(() => {
    if (time == null) return;
    const storage = cache.current;
    const cached = storage.views.get(key);
    if (cached && performance.now() - cached.stored < ARCHIVE_CACHE_MS) {
      setResult(cached.view);
      return;
    }
    const controller = new AbortController();
    const {signal} = controller;
    const timer = setTimeout(async () => {
      lastRequest.current = performance.now();
      const options = new URLSearchParams({time, low, high, rows, width: 1024});
      try {
        const response = await fetch('/api/spectrum-archive/view?' + options, {signal});
        if (!response.ok) throw new Error('Archive unavailable');
        const buffer = await response.arrayBuffer();
        const length = new DataView(buffer).getUint32(0, true);
        const header = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 4, length)));
        const data = new Uint8Array(buffer, 4 + length);
        if (data.length !== header.trace_count + header.rows * header.width) throw new Error('Incomplete archive view');
        const trace = Float32Array.from(data.subarray(0, header.trace_count), value => value ? value - POWER_OFFSET : -Infinity);
        const frame = {number: header.time, low: header.trace_low, high: header.trace_low + header.trace_step * trace.length,
          seconds: header.seconds, hops: header.hops, trace, levels: [trace]};
        if (signal.aborted) return;
        const waterfall = {values: data.subarray(header.trace_count), width: header.width, rows: header.rows, low, high};
        const view = {key, header, frame, waterfall};
        const bytes = buffer.byteLength + trace.byteLength;
        if (header.next != null && bytes <= ARCHIVE_CACHE_BYTES) {
          const resolved = `${header.time}/${low}/${high}/${rows}`;
          const previous = storage.views.get(resolved);
          if (previous) storage.bytes -= previous.bytes;
          storage.views.delete(resolved);
          storage.views.set(resolved, {view: {...view, key: resolved}, bytes, stored: performance.now()});
          storage.bytes += bytes;
          while (storage.bytes > ARCHIVE_CACHE_BYTES) {
            const [oldest, entry] = storage.views.entries().next().value;
            storage.views.delete(oldest);
            storage.bytes -= entry.bytes;
          }
        }
        setResult(view);
      } catch {
        if (!signal.aborted) setFailed(key);
      }
    }, Math.max(0, ARCHIVE_REQUEST_INTERVAL + lastRequest.current - performance.now()));
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [time, low, high, rows, key]);
  return {result: time != null ? result : null, error: time != null && failed === key && result?.key !== key,
    loading: time != null && result?.key !== key && failed !== key};
}
