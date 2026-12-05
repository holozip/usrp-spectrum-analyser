import {decodeDetail} from './spectrumData.js';

self.onmessage = ({data: {id, frame, buffer}}) => {
  try {
    const detail = decodeDetail(frame, buffer);
    const buffers = new Set();
    const sources = [detail, ...Object.values(detail.imageSet ?? {})];
    for (const source of sources) {
      for (const bins of [...source.levels, ...source.peakLevels ?? [], ...source.waterfallLevels ?? []]) {
        buffers.add(bins.buffer);
      }
      if (source.trace) buffers.add(source.trace.buffer);
    }
    self.postMessage({id, detail}, [...buffers]);
  } catch (error) {
    self.postMessage({id, error: error.message});
  }
};
