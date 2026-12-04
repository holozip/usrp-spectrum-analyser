import {useEffect, useId, useRef, useState} from 'react';
import {frequencyLabel, FULL_RANGE} from './spectrumData.js';
import {MAX_BOOKMARK_BANDWIDTH} from './bookmarkSelection.js';
import {SidebarPanel} from './SidebarPanel.jsx';

function BookmarkForm({fields, change, mutate, done}) {
  const notesId = useId();
  const [error, setError] = useState(null);
  const saving = fields.saving;
  const title = useRef(null);
  useEffect(() => {title.current?.focus();}, []);
  function field(name, value) {change({[name]: value});}
  async function save(event) {
    event.preventDefault();
    const frequency = Number(fields.frequency) * 1e6;
    if (!fields.frequency.trim() || !Number.isFinite(frequency) || frequency < FULL_RANGE[0] || frequency > FULL_RANGE[1]) {
      setError('Enter a frequency from 70 to 6000 MHz.'); return;
    }
    if (!fields.title.trim() || fields.title.trim().length > 120) {setError('Enter a title from 1 to 120 characters.'); return;}
    const bandwidth = fields.bandwidth.trim() ? Number(fields.bandwidth) * 1000 : null;
    if (bandwidth !== null && (!Number.isFinite(bandwidth) || bandwidth < 1 || bandwidth > MAX_BOOKMARK_BANDWIDTH)) {
      setError('Enter a bandwidth from 0.001 to 56000 kHz, or leave it blank for unknown.'); return;
    }
    change({saving: true}); setError(null);
    try {
      await mutate(fields.id ? '/' + encodeURIComponent(fields.id) : '', fields.id ? 'PATCH' : 'POST',
        {frequency_hz: frequency, bandwidth_hz: bandwidth, title: fields.title.trim(), modulation: fields.modulation, tag: fields.tag.trim(), notes: fields.notes});
      done();
    } catch (failure) {setError('Could not save bookmark: ' + failure.message + '. Your changes are kept; try Save again.');}
    finally {change({saving: false});}
  }
  return <form className="bookmark-form" onSubmit={save} aria-label={fields.id ? 'Edit bookmark' : 'New bookmark'}
    onKeyDown={event => {if (event.key === 'Escape' && !saving) {event.preventDefault(); done();}}}>
    <h3>{fields.id ? 'Edit bookmark' : 'New bookmark'}</h3>
    <label>Title<input ref={title} value={fields.title} maxLength={120} required disabled={saving}
      onChange={event => field('title', event.target.value)} /></label>
    <label>Frequency (MHz)<input type="number" min="70" max="6000" step="any" required value={fields.frequency} disabled={saving}
      onChange={event => field('frequency', event.target.value)} /></label>
    <label>Bandwidth (kHz)<input type="number" min="0.001" max="56000" step="any" value={fields.bandwidth}
      placeholder="Unknown" disabled={saving} onChange={event => field('bandwidth', event.target.value)} /></label>
    <button type="button" disabled={saving} aria-pressed={fields.selecting} onClick={() => change({selecting: !fields.selecting})}>
      {fields.selecting ? 'Stop selecting on spectrum' : 'Select on spectrum'}</button>
    {fields.selecting && <p>Click or drag in the spectrum, then drag the centre or band edges. Arrow keys adjust a focused handle; Shift makes larger steps. Escape cancels the draft.</p>}
    <label>Modulation<input value={fields.modulation} maxLength={64} placeholder="Unknown" disabled={saving}
      onChange={event => field('modulation', event.target.value)} /></label>
    <label>Tag<input value={fields.tag} maxLength={64} placeholder="e.g. Local FM" disabled={saving}
      onChange={event => field('tag', event.target.value)} /></label>
    <label htmlFor={notesId}>Notes</label>
    <textarea id={notesId} value={fields.notes} maxLength={4096} rows={4} disabled={saving}
      onChange={event => field('notes', event.target.value)} />
    {error && <p className="input-error" role="alert">{error}</p>}
    <div className="bookmark-actions"><button type="submit" disabled={saving}>{saving ? 'Saving…' : 'Save bookmark'}</button>
      <button type="button" disabled={saving} onClick={done}>Cancel</button></div>
  </form>;
}

function BookmarkIcon({path}) {
  return <svg viewBox="0 0 24 24" aria-hidden="true"><path d={path} /></svg>;
}

function BookmarkRow({bookmark, actions, edit, editingDisabled, confirmDelete, setConfirmDelete, removeBookmark}) {
  const [expanded, setExpanded] = useState(false);
  const detailsId = useId();
  const frequency = frequencyLabel(bookmark.frequency_hz, true);
  const bandwidth = bookmark.bandwidth_hz == null ? 'Unknown'
    : (bookmark.bandwidth_hz / 1000).toLocaleString(undefined, {maximumFractionDigits: 3}) + ' kHz';

  return <tbody>
    <tr className="bookmark-row">
      <td>
        <button type="button" className="bookmark-icon-button bookmark-disclosure"
          aria-label={'Notes and details for ' + bookmark.title} aria-expanded={expanded} aria-controls={detailsId}
          title="Notes and details" onClick={() => setExpanded(!expanded)}>
          <BookmarkIcon path="m9 6 6 6-6 6" />
        </button>
      </td>
      <th scope="row" className="bookmark-name" title={bookmark.title}>{bookmark.title}</th>
      <td className="bookmark-frequency">{frequency}</td>
      <td>
        <div className="bookmark-row-actions">
          <button type="button" className="bookmark-icon-button bookmark-add-channel" title="Add channel"
            disabled={actions.addChannelDisabled} aria-label={'+ Channel from ' + bookmark.title}
            onClick={() => void actions.addChannel(bookmark)}><BookmarkIcon path="M12 5v14M5 12h14" /></button>
          <button type="button" className="bookmark-icon-button" title="Edit bookmark"
            disabled={editingDisabled} aria-label={'Edit ' + bookmark.title} onClick={() => edit(bookmark)}>
            <BookmarkIcon path="m15 5 4 4M4 20l4.5-1 11-11a2.8 2.8 0 0 0-4-4l-11 11L4 20Z" />
          </button>
          <button type="button" className="bookmark-icon-button bookmark-delete-button" title="Delete bookmark"
            disabled={editingDisabled} aria-label={'Delete ' + bookmark.title} onClick={() => setConfirmDelete(bookmark.id)}>
            <BookmarkIcon path="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5m4-5v5" />
          </button>
        </div>
      </td>
    </tr>
    <tr id={detailsId} className="bookmark-detail-row" hidden={!expanded}>
      <td colSpan={4}>
        <dl className="bookmark-details">
          <div><dt>Bandwidth</dt><dd>{bandwidth}</dd></div>
          <div><dt>Modulation</dt><dd>{bookmark.modulation || 'Unknown'}</dd></div>
          <div><dt>Tag</dt><dd>{bookmark.tag || '—'}</dd></div>
          {bookmark.notes && <div className="bookmark-notes"><dt>Notes</dt><dd>{bookmark.notes}</dd></div>}
        </dl>
      </td>
    </tr>
    {confirmDelete === bookmark.id && <tr><td colSpan={4} className="bookmark-delete-cell">
      <div className="bookmark-delete" role="group" aria-label={'Confirm deletion of ' + bookmark.title}>
        <p>Delete “{bookmark.title}”? This cannot be undone.</p>
        <div className="bookmark-actions">
          <button type="button" disabled={actions.busy} onClick={() => void removeBookmark(bookmark)}>Confirm delete</button>
          <button type="button" disabled={actions.busy} onClick={() => setConfirmDelete(null)}>Keep bookmark</button>
        </div>
      </div>
    </td></tr>}
  </tbody>;
}

export function BookmarkPanel({store, close, actions, selectedIds, showAll, draft, changeDraft, edit, cancelDraft}) {
  const [confirmDelete, setConfirmDelete] = useState(null);
  const {busy, error} = actions;
  const heading = useRef(null);
  useEffect(() => {heading.current?.focus();}, [selectedIds]);
  const bookmarks = store.bookmarks.filter(bookmark => !selectedIds || selectedIds.includes(bookmark.id))
    .sort((a, b) => a.frequency_hz - b.frequency_hz || a.title.localeCompare(b.title));

  async function removeBookmark(bookmark) {
    if (await actions.remove(bookmark)) setConfirmDelete(null);
  }
  return <SidebarPanel id="bookmarks-panel" label="Spectrum bookmarks" title="Bookmarks"
    closeLabel="Close bookmarks" close={close} headingRef={heading}
    actions={<button type="button" disabled={draft?.saving} onClick={() => edit()}>Add bookmark</button>}>
    {store.error && <div><p className="input-error" role="alert">{store.error}</p><button type="button" onClick={store.retry}>Retry loading</button></div>}
    {error && <p className="input-error" role="alert">{error}</p>}
    {draft && <BookmarkForm key={draft.id ?? 'new'} fields={draft} change={changeDraft} mutate={store.mutate} done={cancelDraft} />}
    {selectedIds && <div className="bookmark-selection"><p>Selected plot group</p><button type="button" onClick={showAll}>Show all bookmarks</button></div>}
    {!store.loaded && !store.error && <p role="status">Loading bookmarks…</p>}
    {store.loaded && !bookmarks.length && <p>{selectedIds ? 'No bookmarks remain in this group.' : 'No bookmarks yet. Add the current view centre, or enter a frequency.'}</p>}
    {bookmarks.length > 0 && <table className="bookmark-table" aria-label="Saved signal bookmarks">
      <thead><tr>
        <th scope="col" className="bookmark-disclosure-column"><span className="visually-hidden">Details</span></th>
        <th scope="col">Bookmark</th>
        <th scope="col" className="bookmark-frequency-column">Frequency</th>
        <th scope="col" className="bookmark-actions-column">Actions</th>
      </tr></thead>
      {bookmarks.map(bookmark => <BookmarkRow key={bookmark.id} bookmark={bookmark} actions={actions} edit={edit}
        editingDisabled={busy || draft?.saving} confirmDelete={confirmDelete} setConfirmDelete={setConfirmDelete}
        removeBookmark={removeBookmark} />)}
    </table>}
  </SidebarPanel>;
}
