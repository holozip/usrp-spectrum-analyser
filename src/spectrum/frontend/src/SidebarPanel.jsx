export function SidebarPanel({id, label, title, closeLabel, close, headingRef, actions, children}) {
  return <aside id={id} className="sidebar-panel" aria-label={label}>
    <div className="sidebar-heading">
      <h2 ref={headingRef} tabIndex={headingRef ? -1 : undefined}>{title}</h2>
      <div className="sidebar-heading-actions">
        {actions}
        <button type="button" aria-label={closeLabel} onClick={close}>Close</button>
      </div>
    </div>
    {children}
  </aside>;
}
