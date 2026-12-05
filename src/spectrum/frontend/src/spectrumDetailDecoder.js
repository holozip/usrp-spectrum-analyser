import {decodeDetail} from './spectrumData.js';

const WORKER_MIN_BYTES = 512 * 1024;

export function createSpectrumDetailDecoder() {
  let worker;
  let disabled = typeof Worker === 'undefined';
  let sequence = 0;
  const pending = new Map();

  function stop(error) {
    disabled = true;
    worker?.terminate();
    worker = null;
    for (const request of pending.values()) request.reject(error);
    pending.clear();
  }

  function start() {
    try {
      worker = new Worker(new URL('./spectrumDetailWorker.js', import.meta.url), {type: 'module'});
    } catch {
      disabled = true;
      return;
    }
    worker.onmessage = ({data: {id, detail, error}}) => {
      const request = pending.get(id);
      if (!request) return;
      pending.delete(id);
      if (error) request.reject(new Error(error));
      else request.resolve(detail);
    };
    worker.onerror = event => {
      event.preventDefault();
      stop(new Error('Spectrum detail worker stopped'));
    };
    worker.onmessageerror = () => stop(new Error('Unexpected spectrum detail worker response'));
  }

  function decode(frame, buffer) {
    if (disabled || buffer.byteLength < WORKER_MIN_BYTES) return decodeDetail(frame, buffer);
    if (!worker) start();
    if (!worker) return decodeDetail(frame, buffer);

    const id = ++sequence;
    const {trace, detail_count, peaks, image_set, waterfall_peaks} = frame;
    const layout = {trace: {length: trace.length}, detail_count, peaks, image_set, waterfall_peaks};
    return new Promise((resolve, reject) => {
      pending.set(id, {resolve, reject});
      try {
        worker.postMessage({id, frame: layout, buffer}, [buffer]);
      } catch (error) {
        stop(error);
      }
    });
  }

  return {decode, close: () => stop(new DOMException('Spectrum polling stopped', 'AbortError'))};
}
