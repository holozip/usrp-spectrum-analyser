import {useState} from 'react';
import {clamp, frequencyLabel} from './spectrumData.js';
import {placeBookmarkFlags, smoothBookmarkPowers} from './bookmarkLayout.js';

function BookmarkTail({flag, member}) {
  const right = flag.left + flag.width;
  const bottom = flag.top + flag.height;
  const beside = member.x < flag.left || member.x > right;
  const x = clamp(member.x, flag.left, right);
  const y = beside ? clamp(member.y, flag.top + 4, bottom - 4) : (member.y < flag.top ? flag.top : bottom);
  const path = `M${x} ${y} L${member.x} ${member.y}`;
  return <g>
    <path className="bookmark-tail-outline" d={path} />
    <path d={path} />
    <circle cx={member.x} cy={member.y} r="3.5" />
  </g>;
}

export function BookmarkFlags({bookmarks, data, layout, power, inspect, tune, tuneDisabled}) {
  const [history, setHistory] = useState(null);
  if (history?.data !== data || history.bookmarks !== bookmarks) {
    setHistory({data, bookmarks, powers: smoothBookmarkPowers(bookmarks, data, history)});
    return null;
  }
  const flags = placeBookmarkFlags(bookmarks, data, layout, power, history.powers);
  return (
    <div className="bookmark-flags" role="group" aria-label="Visible spectrum bookmarks">
      <svg width={layout.width} height={layout.height} aria-hidden="true">
        {flags.flatMap(flag => [...new Map(flag.members.map(member => [member.frequency_hz, member])).values()]
          .map(member => <BookmarkTail key={member.id} flag={flag} member={member} />))}
      </svg>
      {flags.map(flag => {
        const first = flag.members[0];
        const grouped = flag.members.length > 1;
        const description = flag.members.map(member => `${member.title}, ${frequencyLabel(member.frequency_hz, true)}${member.power == null ? ', no trace data' : ', ' + member.power.toFixed(1) + ' dBFS'}`).join('; ');
        const label = (grouped ? 'Inspect bookmarks: ' : 'Tune to ') + description;
        return <button key={first.id} type="button" className="bookmark-flag"
          style={{left: flag.left, top: flag.top, width: flag.width, height: flag.height}}
          title={label} aria-label={label} disabled={!grouped && tuneDisabled}
          onClick={() => grouped ? inspect(flag.members.map(member => member.id)) : tune(first)}>
          <span aria-hidden="true">⚑ </span>{grouped ? `${flag.members.length} bookmarks` : first.title}
        </button>;
      })}
    </div>
  );
}
