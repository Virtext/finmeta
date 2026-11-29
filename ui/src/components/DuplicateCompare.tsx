import { useEffect, useState } from 'react';
import { compareDuplicates, previewDuplicateRemoval, removeDuplicate } from '../api';
import type { DuplicateCompare, DuplicatePreview } from '../api';

const baseName = (p: string) => p.split('/').pop() || p;
export const isYes = (s: string) => s.trim().toLowerCase() === 'yes';
const MODE_TEXT: Record<string, string> = {
  same_folder: 'Both copies are in the same folder.',
  no_radarr: 'Radarr does not know this movie — only the file moves.',
  keep_in_radarr_folder: "The copy you keep is already in Radarr's folder — Radarr is not changed.",
  move_into_radarr_folder: "This file is in Radarr's folder: the copy you keep (with its subtitles) "
    + 'moves into that folder and Radarr is told to use it. If Radarr does not, everything is put back.',
};

/** S15: "Compare files" for a duplicate finding -- one column per file, rows
 *  where the files differ are highlighted -- and "Move to trash…" for ONE file
 *  (preview of every check and move, then the typed file name). */
export default function DuplicateCompareView({ itemIds }: { itemIds: string[] }) {
  const [data, setData] = useState<DuplicateCompare | null>(null);
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);

  const load = async () => {
    setBusy(true);
    setErr(null);
    try { setData(await compareDuplicates(itemIds)); }
    catch (e: any) { setErr(e.message); }
    finally { setBusy(false); }
  };
  const toggle = async () => {
    if (open) { setOpen(false); return; }
    setOpen(true);
    if (!data) await load();
  };

  if (itemIds.length === 0) return null;
  return (
    <div className="dup-compare">
      <button className="btn btn-ghost" onClick={toggle} disabled={busy}>
        {busy ? 'Comparing…' : open ? 'Hide comparison' : 'Compare files'}
      </button>
      {open && err && <div className="field-msg err">{err}</div>}
      {open && data && (
        <>
          {data.warnings.map((w, i) => <div className="field-msg err" key={i}>{w}</div>)}
          {data.files.length < 2 && (
            <div className="field-hint muted">Only one file found — nothing to compare.</div>
          )}
          <div className="dup-compare-scroll">
            <table className="meta-table">
              <thead>
                <tr><th />{data.files.map((_, i) => <th key={i}>File {i + 1}</th>)}</tr>
              </thead>
              <tbody>
                {data.rows.map((r) => (
                  <tr key={r.key} className={r.differs ? 'dup-differs' : undefined}>
                    <th scope="row">{r.label}</th>
                    {r.values.map((v, i) => <td key={i}>{v}</td>)}
                  </tr>
                ))}
                {data.files.length > 1 && (
                  <tr>
                    <th scope="row" />
                    {data.files.map((f, i) => (
                      <td key={i}>
                        {f.exists && f.path && (
                          <button className="btn btn-ghost" onClick={() => setRemoving(f.path)}>
                            Move to trash…
                          </button>
                        )}
                      </td>
                    ))}
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          <div className="field-hint muted">Highlighted rows differ between the files.</div>
          {removing && (
            <RemoveDialog itemIds={itemIds} path={removing}
                          onClose={(changed) => { setRemoving(null); if (changed) void load(); }} />
          )}
        </>
      )}
    </div>
  );
}

function RemoveDialog({ itemIds, path, onClose }: {
  itemIds: string[]; path: string; onClose: (changed: boolean) => void;
}) {
  const [pv, setPv] = useState<DuplicatePreview | null>(null);
  const [typed, setTyped] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [leftovers, setLeftovers] = useState(false);
  const name = baseName(path);

  useEffect(() => {
    setBusy(true);
    setErr(null);
    previewDuplicateRemoval(itemIds, path, leftovers).then(setPv, (e) => setErr(e.message))
      .finally(() => setBusy(false));
    // eslint-disable-next-line react-hooks/exhaustive-deps -- the parent passes a new array each render
  }, [itemIds.join('\n'), path, leftovers]);
  const go = async () => {
    if (!pv?.token) return;
    setBusy(true);
    setErr(null);
    try {
      const m = await removeDuplicate(itemIds, path, pv.token, typed, pv.include_leftovers);
      const how = m.radarr.filter((r) => r.handover).map((r) => `Radarr ${r.instance}: ${r.handover}`);
      setDone(`Moved to the trash${how.length ? ` — ${how.join(', ')}` : ''}. Restore it from "Duplicate trash" above.`);
    } catch (e: any) { setErr(e.message); }
    finally { setBusy(false); }
  };

  return (
    <div className="dup-remove">
      <strong>Move to trash: {name}</strong>
      {busy && !pv && <div className="field-hint muted">Checking…</div>}
      {pv && (
        <>
          <ul className="dup-checks">
            {pv.checks.map((c, i) => (
              <li key={i} className={c.ok ? 'ok' : 'err'}>
                {c.ok ? '✓' : '✗'} {c.name}{c.detail ? <span className="muted"> — {c.detail}</span> : null}
              </li>
            ))}
          </ul>
          {pv.mode && <div className="field-hint">{MODE_TEXT[pv.mode]}</div>}
          {pv.moves.length > 0 && (
            <>
              <div className="field-label">To the trash (nothing else is touched):</div>
              <ul className="dup-moves">
                {pv.moves.map((m, i) => <li key={i}><code>{m.src}</code><br />→ <code>{m.dst}</code></li>)}
              </ul>
            </>
          )}
          {pv.relocations.length > 0 && (
            <>
              <div className="field-label">The copy you keep moves into Radarr's folder:</div>
              <ul className="dup-moves">
                {pv.relocations.map((m, i) => <li key={i}><code>{m.src}</code><br />→ <code>{m.dst}</code></li>)}
              </ul>
            </>
          )}
          {(pv.leftovers.length > 0 || leftovers) && (
            <label className="field-label dup-leftovers">
              <input type="checkbox" checked={leftovers} disabled={busy}
                     onChange={(e) => { setLeftovers(e.target.checked); setTyped(''); }} />
              {' '}Also move what is left in <code>{pv.leftover_dir}</code> to the trash
              ({pv.leftovers.length || pv.moves.filter((m) => m.leftover).length} file(s):{' '}
              {(pv.leftovers.length ? pv.leftovers : pv.moves.filter((m) => m.leftover).map((m) => m.src))
                .map(baseName).join(', ')}) — the folder then disappears from the library
            </label>
          )}
          {pv.radarr.map((r, i) => (
            <div key={i} className="field-hint">
              Radarr {r.instance}: {r.tracks_removed_file
                ? 'points at this file — it will be told to use the copy that stays; if it does not, the file is put back.'
                : 'points at the other copy — not changed.'}
            </div>
          ))}
          {pv.can_execute && !done && (
            <div className="field-row">
              <input className="login-input config-input" placeholder="Type yes to confirm"
                     value={typed} onChange={(e) => setTyped(e.target.value)} />
              <button className="btn btn-danger" disabled={busy || !isYes(typed)} onClick={go}>
                {busy ? 'Moving…' : 'Move to trash'}
              </button>
            </div>
          )}
          {!pv.can_execute && (
            <div className="field-msg err">
              {pv.dry_run && pv.checks.filter((c) => !c.ok).length === 1
                ? 'dry_run is on — this is a preview only.'
                : 'Refused — see the failed check above. Nothing was moved.'}
            </div>
          )}
        </>
      )}
      {err && <div className="field-msg err">{err}</div>}
      {done && <div className="field-msg ok">{done}</div>}
      <button className="btn btn-ghost" onClick={() => onClose(done !== null)}>Close</button>
    </div>
  );
}
