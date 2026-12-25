// The operator's own `playlists:` entries. Same getConfig/putConfig YAML
// round-trip as CustomCollections so server-side validation applies.
import { useEffect, useState } from 'react';
import { getConfig, getPlaylistUsers, putConfig } from '../api';
import * as YAML from 'js-yaml';
import { useServerInfo } from '../serverCaps';
import { NO_RULES, RuleInputs, rulesFromDoc, rulesToDoc, type Rules } from './RuleInputs';

type Row = Rules & { name: string; user: string; library: string; limit: string; sort: string };

const SORTS: Record<string, string> = {
  rating_desc: 'Best rated first', rating_asc: 'Lowest rated first',
  year_desc: 'Newest first', year_asc: 'Oldest first', title: 'Title A–Z',
};

const fromDoc = (p: any): Row => ({
  name: p.name ?? '', user: p.user ?? '', library: p.library ?? '',
  limit: (p.limit ?? 20).toString(), sort: p.sort in SORTS ? p.sort : 'rating_desc',
  ...rulesFromDoc(p.filter),
});

function toDoc(r: Row): any {
  const filter = rulesToDoc(r);
  return {
    name: r.name.trim(), user: r.user, library: r.library, limit: Number(r.limit), sort: r.sort,
    ...(Object.keys(filter).length ? { filter } : {}),
  };
}

function problem(rows: Row[]): string | null {
  const names = rows.map((r) => r.name.trim());
  if (names.some((n) => !n)) return 'Every playlist needs a name';
  if (new Set(names).size !== names.length) return 'Two playlists have the same name';
  const noUser = rows.find((r) => !r.user);
  if (noUser) return `"${noUser.name}": choose a user`;
  const badLimit = rows.find((r) => !Number.isInteger(Number(r.limit)) || Number(r.limit) < 1);
  return badLimit ? `"${badLimit.name}": the number of films must be 1 or more` : null;
}

export default function PlaylistsPanel() {
  const server = useServerInfo().name;
  const [rows, setRows] = useState<Row[]>([]);
  const [libs, setLibs] = useState<string[]>([]);
  const [users, setUsers] = useState<string[]>([]);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    getConfig().then((c) => {
      const all = (c.parsed?.libraries ?? {}) as Record<string, { type?: string }>;
      setLibs(Object.keys(all).filter((l) => all[l].type === 'movies'));
      setRows(((c.parsed?.playlists as any[] | undefined) ?? []).map(fromDoc));
    }).catch((e) => setErr((e as Error).message));
    getPlaylistUsers().then((r) => setUsers(r.users)).catch((e) => setErr((e as Error).message));
  }, []);

  function edit(i: number, patch: Partial<Row>) {
    setRows((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r)));
    setDirty(true);
  }

  async function save() {
    setBusy(true); setErr(null);
    try {
      const wrong = problem(rows);
      if (wrong) throw new Error(wrong);
      const doc = (YAML.load((await getConfig()).yaml) as any) ?? {};
      doc.playlists = rows.map(toDoc);
      await putConfig(YAML.dump(doc, { noRefs: true, lineWidth: -1 }));
      setDirty(false);
      setMsg('Saved'); setTimeout(() => setMsg(null), 3500);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  // The saved value stays selectable even when the server no longer lists it.
  const select = (i: number, key: 'user' | 'library' | 'sort', label: string, options: string[],
                  text: (v: string) => string = (v) => v) => (
    <select className="config-input" aria-label={label} disabled={busy} value={rows[i][key]}
            onChange={(e) => edit(i, { [key]: e.target.value })}>
      {[...new Set([rows[i][key], ...options])].map((v) => (
        <option key={v} value={v}>{v ? text(v) : `${label}…`}</option>
      ))}
    </select>
  );

  return (
    <div>
      <p className="field-hint muted">
        Playlists of movies from one library, for one {server} user. Finmeta takes the films that match
        all the rules you fill in, puts them in order and keeps the first ones. Each run over all
        libraries rebuilds the playlist: films that no longer match are removed, and a playlist with no
        matches is deleted. A playlist you made yourself is never changed, even if it has the same name.
        Removing a row here leaves the playlist in {server}.
      </p>
      <div className="profiles-table-wrap">
        <table className="profiles-table">
          <thead>
            <tr><th>Name</th><th>User</th><th>Library</th><th>Order</th><th>Films</th><th>Rules</th><th></th></tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                <td>
                  <input className="config-input" type="text" aria-label="Name" disabled={busy} value={r.name}
                         placeholder="e.g. Best of the 90s" onChange={(e) => edit(i, { name: e.target.value })} />
                </td>
                <td>{select(i, 'user', 'User', users)}</td>
                <td>{select(i, 'library', 'Library', libs)}</td>
                <td>{select(i, 'sort', 'Order', Object.keys(SORTS), (v) => SORTS[v])}</td>
                <td>
                  <input className="config-input" type="number" min={1} aria-label="Number of films"
                         style={{ width: 70 }} disabled={busy} value={r.limit}
                         onChange={(e) => edit(i, { limit: e.target.value })} />
                </td>
                <td><RuleInputs rules={r} disabled={busy} tv={false} onChange={(patch) => edit(i, patch)} /></td>
                <td>
                  <button className="btn danger" disabled={busy}
                          onClick={() => { setRows((rs) => rs.filter((_, j) => j !== i)); setDirty(true); }}>
                    Remove
                  </button>
                </td>
              </tr>
            ))}
            {rows.length === 0 && (
              <tr><td colSpan={7} className="field-hint muted">No playlists yet — add one below.</td></tr>
            )}
          </tbody>
        </table>
      </div>
      <div className="run-controls">
        <button className="btn" disabled={busy || libs.length === 0}
                onClick={() => {
                  setRows((rs) => [...rs, { ...NO_RULES, name: '', user: users.length === 1 ? users[0] : '',
                    library: libs[0], limit: '20', sort: 'rating_desc' }]);
                  setDirty(true);
                }}>
          + Add playlist
        </button>
        <button className="btn btn-primary" disabled={busy || !dirty} onClick={() => void save()}>
          {busy ? 'Saving…' : 'Save'}
        </button>
      </div>
      {msg && <div className="field-msg ok">{msg}</div>}
      {err && <div className="field-msg err">{err}</div>}
    </div>
  );
}
