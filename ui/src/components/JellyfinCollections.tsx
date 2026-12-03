// Collection manager: every collection Jellyfin has, not only Finmeta's.
// "Finmeta" badge = Finmeta created it (or was handed it) and its runs may
// sync/delete it by name; others are never touched by runs (N3).
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  createJfCollection, deleteJfCollection, editJfCollectionItems, getItemsLight, getLibraries,
  getJfCollectionItems, getJfCollections, itemImageUrl, setJfCollectionManaged, setJfCollectionPoster,
  type JfCollection, type JfCollectionItem,
} from '../api';
import { Badge, Button, Dialog, EmptyState, ErrorState, Input, Skeleton } from '../ui';
import { useServerInfo } from '../serverCaps';

interface Hit { id: string; name: string; lib: string; }

export default function JellyfinCollections() {
  const server = useServerInfo().name;
  const [list, setList] = useState<JfCollection[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [newName, setNewName] = useState('');
  const [toDelete, setToDelete] = useState<JfCollection[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [posterFor, setPosterFor] = useState<string | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    getJfCollections().then((r) => { setList(r.collections); setErr(null); })
      .catch((e) => setErr((e as Error).message));
  }, []);
  useEffect(load, [load]);

  async function act(fn: () => Promise<unknown>) {
    setBusy(true);
    try { await fn(); load(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }

  // One at a time so a failure names the collection and the rest still go.
  async function deleteMany(cs: JfCollection[]) {
    const failed: string[] = [];
    for (const c of cs) {
      try { await deleteJfCollection(c.id); } catch (e) { failed.push(`${c.name}: ${(e as Error).message}`); }
    }
    setSelected(new Set());
    if (failed.length) throw new Error(`Could not delete ${failed.join('; ')}`);
  }

  function toggle(id: string) {
    setSelected((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  }

  const chosen = list?.filter((c) => selected.has(c.id)) ?? [];
  const allSelected = !!list?.length && chosen.length === list.length;

  if (list === null && !err) return <Skeleton height={120} />;

  return (
    <div>
      {err && <ErrorState title="Collection request failed" description={err} />}
      <form
        style={{ display: 'flex', gap: 8, alignItems: 'flex-end', margin: '12px 0' }}
        onSubmit={(e) => {
          e.preventDefault();
          if (newName.trim()) act(() => createJfCollection(newName.trim()).then(() => setNewName('')));
        }}
      >
        <Input label="New collection" value={newName} placeholder="Name"
               onChange={(e) => setNewName(e.target.value)} />
        <Button type="submit" variant="primary" disabled={busy || !newName.trim()}>Create</Button>
      </form>
      <p className="muted" style={{ fontSize: 13 }}>
        <Badge tone="accent">Finmeta</Badge> = Finmeta's own runs keep it in sync; collections without it are
        never changed by a run.
      </p>
      <input ref={fileRef} type="file" accept="image/jpeg,image/png" hidden
             onChange={(e) => {
               const f = e.target.files?.[0]; const id = posterFor;
               e.target.value = '';
               if (f && id) act(() => setJfCollectionPoster(id, f));
             }} />
      {list && list.length > 0 && (
        <div style={{ display: 'flex', gap: 12, alignItems: 'center', margin: '8px 0' }}>
          <label style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
            <input type="checkbox" checked={allSelected}
                   onChange={() => setSelected(allSelected ? new Set() : new Set(list.map((c) => c.id)))} />
            Select all
          </label>
          <Button size="sm" variant="danger" disabled={busy || chosen.length === 0}
                  onClick={() => setToDelete(chosen)}>
            Delete selected ({chosen.length})
          </Button>
        </div>
      )}
      {list && list.length === 0 && <EmptyState title={`No collections in ${server} yet`} />}
      {list?.map((c) => (
        <div key={c.id} className="fm-card" style={{ marginBottom: 8, padding: 10 }}>
          <div style={{ display: 'flex', gap: 12, alignItems: 'center' }}>
            <input type="checkbox" aria-label={`Select ${c.name}`} checked={selected.has(c.id)}
                   onChange={() => toggle(c.id)} />
            {c.has_image
              ? <img src={itemImageUrl(c.id, 'poster', 120, c.image_tag)} alt="" width={40} height={60}
                     style={{ objectFit: 'cover', borderRadius: 4 }} />
              : <div style={{ width: 40, height: 60, borderRadius: 4, background: 'var(--surface-2)' }} />}
            <button type="button" className="fm-btn fm-btn--ghost" style={{ flex: 1, justifyContent: 'flex-start' }}
                    aria-expanded={open === c.id} onClick={() => setOpen(open === c.id ? null : c.id)}>
              <strong>{c.name}</strong>
              <span className="muted" style={{ marginLeft: 8 }}>{c.child_count ?? '?'} titles</span>
            </button>
            {c.managed && <Badge tone="accent">Finmeta</Badge>}
            <Button size="sm" variant="ghost" disabled={busy}
                    title={c.managed ? 'Finmeta runs stop syncing or deleting this collection'
                                     : 'Finmeta runs may sync or delete this collection when one of its own collections has the same name'}
                    onClick={() => act(() => setJfCollectionManaged(c.id, !c.managed))}>
              {c.managed ? 'Release' : 'Let Finmeta manage'}
            </Button>
            <Button size="sm" variant="ghost" disabled={busy}
                    title="Upload your own poster (JPEG/PNG). Finmeta's runs never replace an existing poster."
                    onClick={() => { setPosterFor(c.id); fileRef.current?.click(); }}>
              Poster…
            </Button>
            <Button size="sm" variant="danger" disabled={busy} onClick={() => setToDelete([c])}>Delete</Button>
          </div>
          {open === c.id && <Members id={c.id} onChanged={load} />}
        </div>
      ))}
      <Dialog
        open={toDelete.length > 0}
        onClose={() => setToDelete([])}
        title={toDelete.length === 1 ? `Delete "${toDelete[0].name}"?` : `Delete ${toDelete.length} collections?`}
        actions={<>
          <Button onClick={() => setToDelete([])}>Cancel</Button>
          <Button variant="danger" disabled={busy}
                  onClick={() => { const cs = toDelete; setToDelete([]); act(() => deleteMany(cs)); }}>
            {toDelete.length === 1 ? 'Delete collection' : `Delete ${toDelete.length} collections`}
          </Button>
        </>}
      >
        Removes only the collection{toDelete.length === 1 ? '' : 's'} from {server}. The movies and shows
        in {toDelete.length === 1 ? 'it' : 'them'} and their files are not touched.
        {toDelete.length > 1 && (
          <ul style={{ maxHeight: 160, overflow: 'auto' }}>{toDelete.map((c) => <li key={c.id}>{c.name}</li>)}</ul>
        )}
        {toDelete.some((c) => !c.managed) && ' Finmeta did not create all of these.'}
      </Dialog>
    </div>
  );
}

function Members({ id, onChanged }: { id: string; onChanged: () => void }) {
  const [items, setItems] = useState<JfCollectionItem[] | null>(null);
  const [q, setQ] = useState('');
  const [hits, setHits] = useState<Hit[]>([]);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(() => {
    getJfCollectionItems(id).then((r) => setItems(r.items)).catch((e) => setErr((e as Error).message));
  }, [id]);
  useEffect(load, [load]);

  useEffect(() => {
    if (q.trim().length < 2) { setHits([]); return; }
    const t = window.setTimeout(() => {
      getLibraries().then((libs) => Promise.all(libs.libraries.map((l) =>
        getItemsLight(l.name, { limit: 8, offset: 0, search: q.trim() })
          .then((r) => r.items.map((it) => ({ id: it.item_id, name: it.item_name, lib: l.name })))
          .catch(() => [] as Hit[]))))
        .then((per) => setHits(per.flat()));
    }, 300);
    return () => window.clearTimeout(t);
  }, [q]);

  async function edit(add: string[], remove: string[]) {
    try { await editJfCollectionItems(id, add, remove); load(); onChanged(); }
    catch (e) { setErr((e as Error).message); }
  }

  const have = new Set(items?.map((i) => i.id));
  return (
    <div style={{ marginTop: 10, paddingLeft: 52 }}>
      {err && <p className="error">{err}</p>}
      {items === null ? <Skeleton height={40} /> : (
        <ul style={{ listStyle: 'none', padding: 0, margin: 0 }}>
          {items.length === 0 && <li className="muted">Empty.</li>}
          {items.map((it) => (
            <li key={it.id} style={{ display: 'flex', justifyContent: 'space-between', padding: '2px 0' }}>
              <span>{it.name}{it.year ? ` (${it.year})` : ''}</span>
              <Button size="sm" variant="ghost" onClick={() => edit([], [it.id])}>Remove</Button>
            </li>
          ))}
        </ul>
      )}
      <Input label="Add a title" value={q} placeholder="Search your libraries"
             onChange={(e) => setQ(e.target.value)} />
      {hits.filter((h) => !have.has(h.id)).map((h) => (
        <div key={h.id} style={{ display: 'flex', justifyContent: 'space-between', padding: '2px 0' }}>
          <span>{h.name} <span className="muted">· {h.lib}</span></span>
          <Button size="sm" onClick={() => edit([h.id], [])}>Add</Button>
        </div>
      ))}
    </div>
  );
}
