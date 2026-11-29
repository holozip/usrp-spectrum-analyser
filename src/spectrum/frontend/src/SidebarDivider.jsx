import {useEffect, useRef, useState} from 'react';
import {clamp} from './spectrumData.js';

const WIDTH_KEY = 'usrp-spectrum-analyser.sidebar-width';

export function savedSidebarWidth() {
  try {
    const width = Number(window.localStorage.getItem(WIDTH_KEY));
    return Number.isFinite(width) && width > 0 ? width : null;
  } catch {
    return null;
  }
}

function saveWidth(width) {
  try {
    window.localStorage.setItem(WIDTH_KEY, String(width));
  } catch {
    // Resizing still works when browser storage is restricted.
  }
}

function resizeBounds(area, sidebar, divider) {
  if (!divider.offsetWidth) return null;
  const style = getComputedStyle(area);
  const min = parseFloat(style.getPropertyValue('--sidebar-min'));
  const spectrumMin = parseFloat(style.getPropertyValue('--spectrum-min-width'));
  return {min, max: Math.max(min, area.clientWidth - spectrumMin - divider.offsetWidth), current: sidebar.offsetWidth};
}

export function SidebarDivider({workspace, sidebar, hidden, setWidth}) {
  const divider = useRef(null);
  const drag = useRef(null);
  const [limits, setLimits] = useState(null);
  const [resizing, setResizing] = useState(false);

  useEffect(() => {
    const observer = new ResizeObserver(() => setLimits(resizeBounds(workspace.current, sidebar.current, divider.current)));
    observer.observe(workspace.current);
    observer.observe(sidebar.current);
    observer.observe(divider.current);
    return () => observer.disconnect();
  }, [workspace, sidebar]);

  function startResize(event) {
    if (!event.isPrimary || event.button !== 0 || drag.current) return;
    drag.current = {id: event.pointerId, x: event.clientX, startWidth: sidebar.current.offsetWidth, width: null};
    setResizing(true);
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function move(event) {
    const active = drag.current;
    if (active?.id !== event.pointerId) return;
    const bounds = resizeBounds(workspace.current, sidebar.current, divider.current);
    if (!bounds) return;
    const {min, max} = bounds;
    active.width = clamp(Math.round(active.startWidth + active.x - event.clientX), min, max);
    setWidth(active.width);
  }

  function stopResize(event) {
    const active = drag.current;
    if (active?.id !== event.pointerId) return;
    if (active.width !== null) saveWidth(active.width);
    drag.current = null;
    setResizing(false);
  }

  function handleKeyDown(event) {
    const bounds = resizeBounds(workspace.current, sidebar.current, divider.current);
    if (!bounds) return;
    const {min, max, current} = bounds;
    const positions = {ArrowLeft: current + 16, ArrowRight: current - 16, Home: min, End: max};
    if (!Object.hasOwn(positions, event.key)) return;
    event.preventDefault();
    const width = clamp(positions[event.key], min, max);
    setWidth(width);
    saveWidth(width);
  }

  return <div className={`sidebar-divider${resizing ? ' resizing' : ''}`} ref={divider} hidden={hidden}
    role="separator" tabIndex={0} aria-orientation="vertical" aria-controls="receiver-sidebar" aria-label="Side panel width"
    aria-valuemin={limits?.min} aria-valuemax={limits?.max} aria-valuenow={limits?.current}
    aria-valuetext={limits ? `${limits.current} pixels` : undefined} title="Drag to resize the side panel"
    onPointerDown={startResize} onPointerMove={move} onLostPointerCapture={stopResize} onKeyDown={handleKeyDown} />;
}
