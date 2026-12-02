import {useState} from 'react';
import {clamp, frequencyLabel} from './spectrumData.js';
import {bookmarkPower, placeBookmarkFlags} from './bookmarkLayout.js';

function BookmarkTail({flag, anchor}) {
  const right = flag.left + flag.width;
  const bottom = flag.top + flag.height;
  const beside = anchor.x < flag.left || anchor.x > right;
  const x = clamp(anchor.x, flag.left, right);
  const y = beside ? clamp(anchor.y, flag.top + 4, bottom - 4) : (anchor.y < flag.top ? flag.top : bottom);
  const path = `M${x} ${y} L${anchor.x} ${anchor.y}`;
  return <g>
    <path className="bookmark-tail-outline" d={path} />
    <path d={path} />
    <circle cx={anchor.x} cy={anchor.y} r="3.5" />
  </g>;
}

export function BookmarkFlags({bookmarks, data, layout, power, inspect, addChannel, addChannelDisabled}) {
  const [placement, setPlacement] = useState(null);
  const visible = bookmarks.filter(bookmark => bookmark.frequency_hz >= data.low && bookmark.frequency_hz <= data.high);
  const frequencies = visible.map(bookmark => [bookmark.id, bookmark.frequency_hz])
    .sort(([a], [b]) => a.localeCompare(b));
  // Store the label and tail geometry together, using the trace available when they are placed.
  const key = JSON.stringify([data.low, data.high, data.leg, layout.width, layout.height, layout.top,
    power.low, power.span, frequencies]);
  const sameView = placement?.key === key;
  const hasTrace = (sameView && placement.hasTrace)
    || visible.some(bookmark => bookmarkPower(bookmark.frequency_hz, data) != null);
  if (!sameView || (hasTrace && !placement.hasTrace)) {
    setPlacement({key, hasTrace, flags: placeBookmarkFlags(visible, data, layout, power)});
    return null;
  }
  const {flags} = placement;
  const currentBookmarks = new Map(visible.map(bookmark => [bookmark.id, bookmark]));
  return (
    <div className="bookmark-flags" role="group" aria-label="Visible spectrum bookmarks">
      <svg width={layout.width} height={layout.height} aria-hidden="true">
        {flags.flatMap(flag => [...new Map(flag.members.map(member => [member.frequency_hz, member])).values()]
          .map(anchor => <BookmarkTail key={anchor.id} flag={flag} anchor={anchor} />))}
      </svg>
      {flags.map(flag => {
        const members = flag.members.map(member => currentBookmarks.get(member.id));
        const first = members[0];
        const grouped = members.length > 1;
        const description = members.map(member => {
          const measured = bookmarkPower(member.frequency_hz, data);
          const level = measured == null ? 'no trace data' : `${measured.toFixed(1)} dBFS`;
          return `${member.title}, ${frequencyLabel(member.frequency_hz, true)}, ${level}`;
        }).join('; ');
        const label = (grouped ? 'Inspect bookmarks: ' : '+ Channel from ') + description;
        return <button key={first.id} type="button" className="bookmark-flag"
          style={{left: flag.left, top: flag.top, width: flag.width, height: flag.height}}
          title={label} aria-label={label} disabled={!grouped && addChannelDisabled}
          onClick={() => grouped ? inspect(members.map(member => member.id)) : void addChannel(first)}>
          <span aria-hidden="true">⚑ </span>{grouped ? `${members.length} bookmarks` : first.title}
        </button>;
      })}
    </div>
  );
}
