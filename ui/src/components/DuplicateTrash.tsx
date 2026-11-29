import { useCallback, useEffect, useState } from 'react';
import { emptyDuplicateTrash, getDuplicateTrash, purgeDuplicate, restoreDuplicate } from '../api';
import type { DupTrashEntry } from '../api';
import { isYes } from './DuplicateCompare';

const baseName = (p: string) => p.split('/').pop() || p;
const day = (t: number) => new Date(t * 1000).toLocaleString();

/** S15: duplicate videos moved to the trash -- restore, delete now (typed
 *  yes), empty all (typed yes). Hidden while the trash is empty. */
export default function DuplicateTrash() {
  const [entries, setEntries] = useState<DupTrashEntry[]>([]);
  const [days, setDays] = useState(7);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [purging, setPurging] = useState<string | null>(null);
  const [typed, setTyped] = useState('');

  const load = useCallback(() => {
    getDuplicateTrash().then((r) => { setEntries(r.entries); setDays(r.retention_days); },
                              (e) => setErr(e.message));
  }, []);
  useEffect(load, [load]);

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setErr(null);
    try { await fn(); setPurging(null); setTyped(''); load(); }
    catch (e: any) { setErr(e.message); }
    finally { setBusy(false); }
  };

  const trashed = entries.filter((e) => e.status === 'trashed');
  if (trashed.length === 0 && !err) return null;
  return (
    <section className="health-group dup-trash">
      <h3>Duplicate trash <span className="muted health-group-count">{trashed.length}</span></h3>
      <div className="field-hint muted">
        Files moved here are deleted for good after {days} days. Until then, Restore puts them back exactly where they were.
      </div>
      <ul className="health-rows">
        {trashed.map((e) => {
          const name = baseName(e.remove.path);
          return (
            <li className="health-row" key={e.id}>
              <div className="health-row-main">
                <div className="health-row-head"><strong>{name}</strong>
                  <span className="muted">{e.remove.item_name}</span></div>
                <div className="health-row-path muted">
                  Removed {day(e.created)} · deleted for good {day(e.expires_at)} · {e.moves.length} file(s)
                </div>
                {purging === e.id && (
                  <div className="field-row">
                    <input className="login-input config-input" placeholder="Type yes to delete it for good"
                           value={typed} onChange={(ev) => setTyped(ev.target.value)} />
                    <button className="btn btn-danger" disabled={busy || !isYes(typed)}
                            onClick={() => act(() => purgeDuplicate(e.id, typed))}>Delete for good</button>
                  </div>
                )}
              </div>
              <div className="health-row-actions">
                <button className="btn" disabled={busy} onClick={() => act(() => restoreDuplicate(e.id))}>Restore</button>
                <button className="btn btn-ghost" disabled={busy}
                        onClick={() => { setPurging(purging === e.id ? null : e.id); setTyped(''); }}>Delete now…</button>
              </div>
            </li>
          );
        })}
      </ul>
      {trashed.length > 1 && (
        <div className="field-row">
          <input className="login-input config-input" placeholder="Type yes to delete everything here for good"
                 value={purging === '*' ? typed : ''} onFocus={() => setPurging('*')}
                 onChange={(ev) => setTyped(ev.target.value)} />
          <button className="btn btn-danger" disabled={busy || purging !== '*' || !isYes(typed)}
                  onClick={() => act(() => emptyDuplicateTrash(typed))}>Empty trash</button>
        </div>
      )}
      {err && <div className="field-msg err">{err}</div>}
    </section>
  );
}
