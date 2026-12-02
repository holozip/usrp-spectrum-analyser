import {useEffect, useRef, useState} from 'react';

export function SidebarTabs({tabs, active, select, label = 'Receiver panels', closeTab, closeDisabled}) {
  const list = useRef(null);
  const [focusAfterClose, setFocusAfterClose] = useState(null);

  async function requestClose(id, button) {
    await closeTab(id);
    setFocusAfterClose(button);
  }

  useEffect(() => {
    if (!focusAfterClose) return;
    if (document.activeElement === document.body || document.activeElement === focusAfterClose) {
      list.current?.querySelector('[role="tab"][aria-selected="true"]')?.focus();
    }
    setFocusAfterClose(null);
  }, [focusAfterClose]);

  function navigate(event) {
    if (event.target.getAttribute('role') !== 'tab') return;
    const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End'];
    if (!keys.includes(event.key)) return;
    const available = tabs.filter(tab => !tab.disabled);
    if (!available.length) return;
    const current = available.findIndex(tab => tab.id === active);
    const last = available.length - 1;
    const positions = {ArrowLeft: current <= 0 ? last : current - 1,
      ArrowRight: current === last ? 0 : current + 1, Home: 0, End: last};
    const next = available[positions[event.key]].id;
    event.preventDefault();
    select(next);
    event.currentTarget.querySelector(`#${next}-tab`).focus();
  }

  return <div ref={list} className="sidebar-tabs" role="tablist" aria-label={label} onKeyDown={navigate}>
    {tabs.map(({id, label, detail, disabled, color, closeAction}) => {
      const selected = id === active;
      const name = detail ? `${label} · ${detail}` : label;
      const closeLabel = closeAction && `${closeAction} ${name}`;
      const tab = <button key={id} type="button" role="tab" id={`${id}-tab`}
        aria-controls={`${id}-tabpanel`} aria-selected={selected} tabIndex={selected ? 0 : -1}
        title={detail ? name : undefined} disabled={disabled} onClick={() => select(id)}
        onKeyDown={event => {
          if (event.key === 'Delete' && closeTab && closeLabel && !closeDisabled) {
            event.preventDefault();
            void requestClose(id, event.currentTarget);
          }
        }}>
        {closeTab ? <><span className="channel-tab-name">{label}</span>
          {detail && <span className="channel-tab-frequency">· {detail}</span>}</> : label}
      </button>;
      if (!closeTab) return tab;
      return <div key={id} role="presentation" className="channel-tab" data-selected={selected}
        style={{'--channel-color': color}}>
        {tab}
        {closeLabel && <button type="button" className="channel-tab-close" disabled={closeDisabled}
          aria-label={closeLabel} title={closeLabel} tabIndex={selected ? 0 : -1}
          onClick={event => void requestClose(id, event.currentTarget)}><span aria-hidden="true">×</span></button>}
      </div>;
    })}
  </div>;
}

export function SidebarTabPanel({id, active, children}) {
  return <div className="sidebar-tabpanel" id={`${id}-tabpanel`} role="tabpanel" aria-labelledby={`${id}-tab`}
    hidden={id !== active} tabIndex={0}>{children}</div>;
}
