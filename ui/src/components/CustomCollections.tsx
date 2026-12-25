// Collection Builder: the operator's own `collections:` entries (filter rules
// or hand-picked TMDb ids). Same getConfig/putConfig YAML round-trip as
// CollectionsPanel/TrendingPanel so server-side validation applies.
import { useEffect, useState } from 'react';
import { getConfig, putConfig } from '../api';
import * as YAML from 'js-yaml';
import { useServerInfo } from '../serverCaps';
import { NO_RULES, RuleInputs, rulesFromDoc, rulesToDoc, split, type Rules } from './RuleInputs';

type Row = Rules & {
  type: string; name: string; library: string; tmdb_ids: string;
  raw?: any; // tmdb_collection entries: kept untouched, not editable here
};

function fromDoc(c: any): Row {
  return {
    type: c.type, name: c.name ?? '', library: c.library ?? '',
    ...rulesFromDoc(c.filter), tmdb_ids: (c.tmdb_ids ?? []).join(', '),
    raw: c.type === 'tmdb_collection' ? c : undefined,
  };
}

function toDoc(r: Row): any {
  if (r.raw) return r.raw;
  const base = { type: r.type, name: r.name.trim(), library: r.library };
  if (r.type === 'list') {
    const ids = split(r.tmdb_ids).map(Number);
    if (ids.some((n) => !Number.isInteger(n))) throw new Error(`"${r.name}": TMDb ids must be whole numbers`);
    return { ...base, tmdb_ids: ids };
  }
  return { ...base, filter: rulesToDoc(r) };
}

export default function CustomCollections() {
  const server = useServerInfo().name;
  const [rows, setRows] = useState<Row[]>([]);
  const [libs, setLibs] = useState<Record<string, { type?: string }>>({});
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    getConfig().then((c) => {
      setLibs(c.parsed?.libraries ?? {});
      setRows(((c.parsed?.collections as any[] | undefined) ?? []).map(fromDoc));
    }).catch((e) => setErr((e as Error).message));
  }, []);

  function edit(i: number, patch: Partial<Row>) {
    setRows((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r)));
    setDirty(true);
  }

  function add() {
    setRows((rs) => [...rs, { type: 'filter', name: '', library: Object.keys(libs)[0] ?? '',
      ...NO_RULES, tmdb_ids: '' }]);
    setDirty(true);
  }

  async function save() {
    setBusy(true); setErr(null);
    try {
      if (rows.some((r) => !r.name.trim())) throw new Error('Every collection needs a name');
      const collections = rows.map(toDoc);
      const d = await getConfig();
      let doc: any;
      try { doc = (YAML.load(d.yaml) as any) ?? {}; } catch { doc = {}; }
      doc.collections = collections;
      await putConfig(YAML.dump(doc, { noRefs: true, lineWidth: -1 }));
      setDirty(false);
      setMsg('Saved'); setTimeout(() => setMsg(null), 3500);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const input = (i: number, key: keyof Row, props: Record<string, unknown> = {}) => (
    <input className="config-input" disabled={busy} value={rows[i][key] as string}
           onChange={(e) => edit(i, { [key]: e.target.value })} {...props} />
  );

  return (
    <div className="custom-collections">
      <h4>Your collections</h4>
      <p className="field-hint muted">
        Build your own collections from one library — either by rules (all the ones you fill in must
        match; within one field, any of the names is enough) or from a hand-picked list of TMDb ids. On a
        full plan/apply they are kept exactly in sync: items that stop matching are removed, and
        a collection with no matches is deleted. A {server} collection Finmeta did not make
        is left alone, so pick a name you don't already use. Genre names follow the configured metadata
        language (e.g. "Horror" for en-US). People, studios and networks are named as on TMDb.
      </p>
      <div className="profiles-table-wrap">
        <table className="profiles-table">
          <thead>
            <tr><th>Name</th><th>Library</th><th>Type</th><th>Rules</th><th></th></tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                <td>{r.raw ? r.name : input(i, 'name', { type: 'text', placeholder: 'e.g. 90s Horror' })}</td>
                <td>
                  {r.raw ? r.library : (
                    <select className="config-input" disabled={busy} value={r.library}
                            onChange={(e) => edit(i, { library: e.target.value })}>
                      {Object.keys(libs).map((l) => <option key={l} value={l}>{l}</option>)}
                    </select>
                  )}
                </td>
                <td>
                  {r.raw ? 'TMDb collection' : (
                    <select className="config-input" disabled={busy} value={r.type}
                            onChange={(e) => edit(i, { type: e.target.value })}>
                      <option value="filter">Rules</option>
                      <option value="list">Hand-picked</option>
                    </select>
                  )}
                </td>
                <td>
                  {r.raw && <span className="field-hint muted">Never built. Remove it and use the Franchise collections preset.</span>}
                  {!r.raw && r.type === 'list' &&
                    input(i, 'tmdb_ids', { type: 'text', placeholder: 'TMDb ids, e.g. 27205, 157336' })}
                  {!r.raw && r.type === 'filter' && (
                    <RuleInputs rules={r} disabled={busy} tv={libs[r.library]?.type === 'tvshows'}
                                onChange={(patch) => edit(i, patch)} />
                  )}
                </td>
                <td>
                  <button className="btn danger" disabled={busy}
                          onClick={() => { setRows((rs) => rs.filter((_, j) => j !== i)); setDirty(true); }}>
                    Remove
                  </button>
                </td>
              </tr>
            ))}
            {rows.length === 0 && (
              <tr><td colSpan={5} className="field-hint muted">No collections yet — add one below.</td></tr>
            )}
          </tbody>
        </table>
      </div>
      <div className="run-controls">
        <button className="btn" disabled={busy || Object.keys(libs).length === 0} onClick={add}>+ Add collection</button>
        <button className="btn btn-primary" disabled={busy || !dirty} onClick={() => void save()}>
          {busy ? 'Saving…' : 'Save'}
        </button>
      </div>
      {msg && <div className="field-msg ok">{msg}</div>}
      {err && <div className="field-msg err">{err}</div>}
    </div>
  );
}
