import { useEffect, useState } from 'react';
import { getFieldLocks, lockField, unlockField } from '../api';
import type { FieldValue } from '../api';

export const LABELS: Record<string, string> = {
  title: 'Title', originaltitle: 'Original title', genres: 'Genres', plot: 'Overview',
  premiered: 'Premiere date', mpaa: 'Age rating',
};

export const show = (v: FieldValue | undefined): string =>
  v == null ? '—' : Array.isArray(v) ? v.join(', ') : v;

/**
 * 2.4 metadata field locks. A locked field keeps the value shown when it was
 * locked: Finmeta's NFO writes that value instead of TMDb's. Only Finmeta's
 * own NFO is affected; the media server's item lock is never changed.
 */
export default function FieldLocks({ itemId, onChanged }: { itemId: string; onChanged?: () => void }) {
  const [fields, setFields] = useState<string[]>([]);
  const [current, setCurrent] = useState<Record<string, FieldValue>>({});
  const [locked, setLocked] = useState<Record<string, FieldValue>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setErr(null);
    getFieldLocks(itemId).then((d) => {
      if (!alive) return;
      setFields(d.fields ?? []); setCurrent(d.current ?? {}); setLocked(d.locked);
    }).catch((e: any) => { if (alive) setErr(e.message); });
    return () => { alive = false; };
  }, [itemId]);

  const toggle = (field: string) => {
    setBusy(field); setErr(null);
    (field in locked ? unlockField(itemId, field) : lockField(itemId, field))
      .then((d) => { setLocked(d.locked); onChanged?.(); })
      .catch((e: any) => setErr(e.message))
      .finally(() => setBusy(null));
  };

  if (!fields.length && !err) return null;
  return (
    <div className="field-locks">
      <h4>
        Metadata locks{' '}
        <span className="muted" title="A locked field keeps this value in Finmeta's NFO instead of the source's. Only where Finmeta writes the NFO (not one Radarr or Sonarr owns). The media server's own item lock is never changed.">ⓘ</span>
      </h4>
      {err && <div className="error pad">{err}</div>}
      <table className="meta-table">
        <thead><tr><th>Field</th><th>Value</th><th /></tr></thead>
        <tbody>
          {fields.map((f) => {
            const isLocked = f in locked;
            return (
              <tr key={f}>
                <td className="meta-kind">{isLocked ? '🔒' : ''} {LABELS[f] ?? f}</td>
                <td className="meta-path">
                  {show(isLocked ? locked[f] : current[f])}
                  {isLocked && show(current[f]) !== show(locked[f]) && (
                    <div className="muted">Server now shows: {show(current[f])}</div>
                  )}
                </td>
                <td className="meta-actions">
                  <button
                    className="btn btn-ghost" disabled={busy !== null || (!isLocked && current[f] == null)}
                    title={isLocked ? 'Let the source update this field again' : 'Keep this value in the NFO'}
                    onClick={() => toggle(f)}>
                    {busy === f ? '…' : isLocked ? 'Unlock' : 'Lock'}
                  </button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
