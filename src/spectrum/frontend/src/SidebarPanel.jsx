export function SidebarPanel({id, label, title, closeLabel, close, headingRef, hidden, children}) {
  return <aside id={id} className="sidebar-panel" aria-label={label} hidden={hidden}>
    <div className="sidebar-heading">
      <h2 ref={headingRef} tabIndex={headingRef ? -1 : undefined}>{title}</h2>
      <button type="button" aria-label={closeLabel} onClick={close}>Close</button>
    </div>
    {children}
  </aside>;
}
