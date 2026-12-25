// Pick the right TMDb title for an item the media server has matched wrong.
import { useCallback, useEffect, useState } from 'react';
import { fixMatch, forgetMatch, proxyUrl, searchMatch, type MatchSearch } from '../api';
import { useServerInfo } from '../serverCaps';

export default function FixMatch({ itemId, startOpen = false, onChanged }: {
  itemId: string; startOpen?: boolean; onChanged: () => void;
}) {
  const server = useServerInfo().name;
  const [open, setOpen] = useState(startOpen);
  const [q, setQ] = useState('');
  const [found, setFound] = useState<MatchSearch | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const run = useCallback(async (work: () => Promise<unknown>) => {
    setBusy(true); setErr(null);
    try { await work(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  }, []);
  const search = useCallback((text: string) => run(async () => {
    const r = await searchMatch(itemId, text);
    setFound(r); setQ(r.query);
  }), [itemId, run]);

  useEffect(() => { if (open) void search(''); }, [open, search]);

  const current = found ? found.fixed_id ?? found.server_id : null;
  return (
    <div className="fix-match">
      <button className="btn btn-ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
        {open ? '▾' : '▸'} Wrong title? Fix match
      </button>
      {open && (
        <>
          <form className="run-controls" onSubmit={(e) => { e.preventDefault(); void search(q); }}>
            <input className="config-input" type="text" aria-label="Title or TMDb id" placeholder="Title or TMDb id"
                   value={q} onChange={(e) => setQ(e.target.value)} />
            <button className="btn" type="submit" disabled={busy}>{busy ? 'Working…' : 'Search TMDb'}</button>
            {found?.fixed_id && (
              <button className="btn" type="button" disabled={busy}
                      onClick={() => void run(async () => { await forgetMatch(itemId); onChanged(); await search(q); })}>
                Use {server}'s match again
              </button>
            )}
          </form>
          <p className="field-hint muted">
            Your choice is kept by Finmeta. Nothing is written until you apply the item. If {server} later
            gets another id for this title, that id is used instead.
          </p>
          {err && <div className="field-msg err">{err}</div>}
          {found && !busy && found.results.length === 0 && <p className="muted">TMDb found nothing for that.</p>}
          <ul className="fix-match-list">
            {found?.results.map((r) => (
              <li key={r.tmdb_id}>
                {r.poster ? <img src={proxyUrl('poster', r.poster)} alt="" loading="lazy" /> : <span className="fix-match-none" />}
                <div>
                  <strong>{r.title}</strong> <span className="muted">{r.year || 'no year'} · TMDb {r.tmdb_id}</span>
                  <p className="muted">{r.overview}</p>
                </div>
                {String(r.tmdb_id) === current ? <span className="muted">In use</span> : (
                  <button className="btn" disabled={busy}
                          onClick={() => void run(async () => {
                            await fixMatch(itemId, r.tmdb_id); setOpen(false); onChanged();
                          })}>
                    Use this
                  </button>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}
