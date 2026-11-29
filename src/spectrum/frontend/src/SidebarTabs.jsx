export function SidebarTabs({tabs, active, select}) {
  function navigate(event) {
    const keys = ['ArrowLeft', 'ArrowRight', 'Home', 'End'];
    if (!keys.includes(event.key)) return;
    const available = tabs.filter(tab => !tab.disabled);
    const current = available.findIndex(tab => tab.id === active);
    const last = available.length - 1;
    const positions = {ArrowLeft: current <= 0 ? last : current - 1,
      ArrowRight: current === last ? 0 : current + 1, Home: 0, End: last};
    const next = available[positions[event.key]].id;
    event.preventDefault();
    select(next);
    event.currentTarget.querySelector(`#${next}-tab`).focus();
  }

  return <div className="sidebar-tabs" role="tablist" aria-label="Receiver panels" onKeyDown={navigate}>
    {tabs.map(({id, label, disabled}) => <button key={id} type="button" role="tab" id={`${id}-tab`}
      aria-controls={`${id}-tabpanel`} aria-selected={id === active} tabIndex={id === active ? 0 : -1}
      disabled={disabled} onClick={() => select(id)}>{label}</button>)}
  </div>;
}

export function SidebarTabPanel({id, active, children}) {
  return <div className="sidebar-tabpanel" id={`${id}-tabpanel`} role="tabpanel" aria-labelledby={`${id}-tab`}
    hidden={id !== active} tabIndex={0}>{children}</div>;
}
