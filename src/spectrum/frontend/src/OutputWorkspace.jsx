import {memo, useCallback, useEffect, useMemo, useRef, useState} from 'react';
import {BURST_FSK_MODES} from './channelSettings.js';
import {OutputDetails} from './OutputDetails.jsx';
import {acarsRecords, airbandRecords, burstFskRecords, OUTPUT_TYPES, pagerRecords, telemetryRecords} from './outputRecords.js';
import {fetchAcarsLog, fetchBurstFskLog, fetchPagingLog, fetchTelemetryLog} from './receiverApi.js';
import {useOutputLog} from './useOutputLog.js';

const dayFormat = new Intl.DateTimeFormat(undefined, {dateStyle: 'medium', timeZone: 'UTC'});
const timeFormat = new Intl.DateTimeFormat(undefined, {hourCycle: 'h23', hour: '2-digit', minute: '2-digit',
  second: '2-digit', timeZone: 'UTC'});
const FACETS = {pager: ['Protocol', 'All protocols'], acars: ['ACARS label', 'All labels'],
  burst_fsk: ['Protocol', 'All protocols'], airband: ['Channel', 'All channels']};

const OutputList = memo(function OutputList({items, byAircraft, selected, select}) {
  const groups = Map.groupBy(items, item => byAircraft ? item.aircraft : dayFormat.format(item.time));
  return [...groups].map(([heading, group]) => <div key={heading} className="output-group">
    <h3>{heading}</h3>
    <ol aria-label={byAircraft ? `ACARS messages for ${heading}` : `Output for ${heading}`}>
      {group.map(item => <li key={item.id}>
        <button type="button" className="output-row" aria-current={item.id === selected ? 'true' : undefined}
          onClick={event => select(item.id, event.detail === 0)}>
          <time dateTime={item.timestamp}>{timeFormat.format(item.time)}</time>
          <span className="output-kind" data-type={item.type}>{OUTPUT_TYPES[item.type]}</span>
          <span className="output-row-message"
            data-has-estimates={item.estimatedTemperature || item.estimatedBatteryVoltage ? true : undefined}>
            <strong>{item.title}</strong>{' '}
            <span className="output-row-summary">· {item.summary}</span>
          </span>
        </button>
      </li>)}
    </ol>
  </div>);
});

export default function OutputWorkspace({open, close, type, setType, listen, band, playback, disconnected}) {
  const list = useRef(null);
  const reader = useRef(null);
  const [query, setQuery] = useState('');
  const [facets, setFacets] = useState({});
  const [byAircraft, setByAircraft] = useState(false);
  const [showToneOnly, setShowToneOnly] = useState(false);
  const [minutes, setMinutes] = useState(0);
  const [now, setNow] = useState(Date.now);
  const [selectedId, setSelectedId] = useState(null);
  const [paused, setPaused] = useState(null);
  const receiverId = band?.archive_id;
  const pager = useOutputLog(fetchPagingLog, listen?.paging_revision, receiverId, open && !disconnected);
  const acars = useOutputLog(fetchAcarsLog, listen?.acars_revision, receiverId, open && !disconnected);
  const telemetry = useOutputLog(fetchTelemetryLog, listen?.telemetry_revision, receiverId, open && !disconnected);
  const burstFsk = useOutputLog(fetchBurstFskLog, listen?.burst_fsk_revision, receiverId, open && !disconnected);
  const timeline = playback.timeline?.archive_id === receiverId ? playback.timeline : null;
  const pages = useMemo(() => pagerRecords(pager.messages, receiverId), [pager.messages, receiverId]);
  const messages = useMemo(() => acarsRecords(acars.messages, receiverId), [acars.messages, receiverId]);
  const packets = useMemo(() => telemetryRecords(telemetry.messages, receiverId), [telemetry.messages, receiverId]);
  const bursts = useMemo(() => burstFskRecords(burstFsk.messages, receiverId), [burstFsk.messages, receiverId]);
  const clips = useMemo(() => airbandRecords(timeline?.transmissions, receiverId), [timeline?.transmissions, receiverId]);
  const records = useMemo(() => [...pages, ...messages, ...packets, ...bursts, ...clips].sort((a, b) => b.time - a.time),
    [pages, messages, packets, bursts, clips]);
  const current = useMemo(() => new Map(records.map(item => [item.id, item])), [records]);

  useEffect(() => {
    if (!open || !minutes) return;
    const clock = setInterval(() => setNow(Date.now()), 15_000);
    return () => clearInterval(clock);
  }, [open, minutes]);

  const frozen = paused && paused.receiverId === receiverId ? paused : null;
  const clearedRevision = timeline?.cleared_revision;
  const facet = facets[type] ?? '';
  const cutoff = minutes ? now - minutes * 60_000 : -Infinity;
  const {results, newCount, options, tonesHidden} = useMemo(() => {
    const terms = query.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const matches = item => (type === 'all' || type === item.type) && (!facet || facet === item.facet)
      && item.time >= cutoff && terms.every(term => item.search.includes(term));
    const snapshot = frozen?.items.filter(item => item.type !== 'airband' || frozen.clearedRevision === clearedRevision);
    const displayed = snapshot?.map(item => current.get(item.id) ?? item) ?? records;
    const known = snapshot && new Set(snapshot.map(item => item.id));
    const canShow = item => showToneOnly || !item.toneOnly;
    const matching = displayed.filter(matches);
    const results = matching.filter(canShow);
    const choices = FACETS[type] && displayed.filter(item => item.type === type && canShow(item)).map(item => item.facet);
    return {
      results,
      newCount: known ? records.filter(item => !known.has(item.id) && canShow(item) && matches(item)).length : 0,
      options: choices && [...new Set([...choices, facet])].filter(Boolean).sort(),
      tonesHidden: matching.length > results.length,
    };
  }, [current, records, frozen, clearedRevision, type, facet, cutoff, query, showToneOnly]);
  const selected = results.find(item => item.id === selectedId) ?? results[0];
  if (selected && selected.id !== selectedId) setSelectedId(selected.id);
  const readingId = selected?.id;

  useEffect(() => {
    reader.current.scrollTop = 0;
  }, [readingId]);

  const sources = {
    pager: {loading: pager.messages == null, failed: pager.failed},
    acars: {loading: acars.messages == null, failed: acars.failed},
    telemetry: {loading: listen?.telemetry_revision != null && telemetry.messages == null, failed: telemetry.failed},
    burst_fsk: {loading: listen?.burst_fsk_revision != null && burstFsk.messages == null, failed: burstFsk.failed},
    airband: {loading: timeline == null && band?.available !== false, failed: playback.loadError},
  };
  const visibleSources = type === 'all' ? Object.keys(sources) : [type];
  const failed = visibleSources.filter(source => sources[source].failed).map(source => OUTPUT_TYPES[source]);
  const loading = visibleSources.some(source => sources[source].loading && !sources[source].failed);
  const receiving = [listen?.settings, ...(listen?.channels ?? []).map(channel => channel.settings)]
    .some(settings => type === 'burst_fsk' ? BURST_FSK_MODES.includes(settings?.mode) : settings?.mode === type);
  const waiting = type === 'pager' && receiving ? 'Waiting for pager messages…'
    : type === 'acars' && receiving ? 'Waiting for ACARS messages…'
      : type === 'telemetry' && receiving ? 'Waiting for telemetry packets…'
        : type === 'burst_fsk' && receiving ? 'Waiting for verified bursts…'
        : type === 'airband' && band?.enabled ? 'Waiting for airband recordings…' : 'No output received yet.';

  function scrollToResults() {
    list.current.scrollTop = 0;
  }

  function changeType(source) {
    setType(source);
    scrollToResults();
  }

  const read = useCallback((id, keyboard) => {
    setSelectedId(id);
    if (keyboard) reader.current.focus({preventScroll: true});
  }, []);

  function togglePause() {
    if (frozen) {
      setPaused(null);
      scrollToResults();
    } else {
      setPaused({receiverId, clearedRevision, items: records});
    }
  }

  return <section className="output-workspace" aria-labelledby="output-heading">
    <div className="output-header">
      <h2 id="output-heading">Output</h2>
      <div className="output-live">
        <span role="status">{disconnected ? 'Receiver disconnected' : frozen ? 'Paused' : ''}</span>
        <button type="button" onClick={togglePause} disabled={!frozen && records.length === 0}>
          {newCount ? `Show ${newCount} new ${newCount === 1 ? 'item' : 'items'}` : frozen ? 'Resume updates' : 'Pause updates'}
        </button>
        <button type="button" aria-label="Close output" onClick={close}>Close</button>
      </div>
    </div>
    <div className="output-controls">
      <div className="output-types" role="group" aria-label="Output type">
        {Object.entries(OUTPUT_TYPES).map(([value, label]) => <button key={value} type="button"
          aria-pressed={type === value} onClick={() => changeType(value)}>{label}</button>)}
      </div>
      <div className="output-filters">
        <label className="output-search"><span className="visually-hidden">Search output</span>
          <input type="search" placeholder="Search messages, IDs, or channels" value={query}
            onChange={event => { setQuery(event.target.value); scrollToResults(); }} />
        </label>
        <div className="output-filter">
          <label className="visually-hidden" htmlFor="output-time-range">Time range</label>
          <select id="output-time-range" value={minutes} onChange={event => {
            setMinutes(Number(event.target.value)); setNow(Date.now()); scrollToResults();
          }}>
            <option value="0">Any time</option><option value="15">Last 15 minutes</option>
            <option value="60">Last hour</option><option value="1440">Last 24 hours</option>
          </select>
        </div>
        {options && <div className="output-filter">
          <label className="visually-hidden" htmlFor="output-facet">{FACETS[type][0]}</label>
          <select id="output-facet" value={facet}
            onChange={event => { setFacets({...facets, [type]: event.target.value}); scrollToResults(); }}>
            <option value="">{FACETS[type][1]}</option>
            {options.map(option => <option key={option}>{option}</option>)}
          </select>
        </div>}
        {type === 'acars' && <div className="output-filter">
          <label className="visually-hidden" htmlFor="output-group">Group messages</label>
          <select id="output-group" value={byAircraft ? 'aircraft' : 'time'} onChange={event => {
            setByAircraft(event.target.value === 'aircraft'); scrollToResults();
          }}>
            <option value="time">By date</option><option value="aircraft">By aircraft</option>
          </select>
        </div>}
        {(type === 'all' || type === 'pager') && <label className="output-checkbox">
          <input type="checkbox" checked={showToneOnly} onChange={event => {
            setShowToneOnly(event.target.checked); scrollToResults();
          }} />
          Show tone-only pages
        </label>}
      </div>
    </div>
    {failed.length > 0 && !disconnected && <p className="output-load-error" role="status">
      Could not load {failed.join(', ')} output. Retrying…
    </p>}
    <div className="output-body">
      <div className="output-results" role="region" aria-label="Output results" ref={list}>
        <div className="output-list-heading">
          <span>UTC time</span><span>Source</span><span>Message</span>
        </div>
        {results.length > 0
          ? <OutputList items={results} byAircraft={type === 'acars' && byAircraft} selected={selected.id} select={read} />
          : <p className="output-empty">{disconnected ? 'Waiting for the receiver connection.'
            : loading ? 'Loading output…' : failed.length ? 'Output is temporarily unavailable.'
              : tonesHidden ? 'Only tone-only pages match. Enable Show tone-only pages to see them.'
                : query.trim() || facet || minutes ? 'No matching output.' : waiting}</p>}
      </div>
      <div className="output-reader" role="region" aria-label="Reading pane" ref={reader} tabIndex={-1} hidden={!selected}>
        <OutputDetails key={selected?.id} item={selected} playback={playback} retained={current.has(selected?.id)} />
      </div>
    </div>
  </section>;
}
