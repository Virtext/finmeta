// S9f2: built-in preset collections (seasonal genre + chart), toggled on/off.
// Same getConfig/putConfig round-trip as TrendingPanel/SchedulesPanel so
// server-side validation applies; persists immediately on toggle (no Save
// step), same UX as the Overlays-tab pack Activate/Deactivate buttons.
import { useCallback, useEffect, useRef, useState } from 'react';
import { getCollectionPresets, getConfig, putConfig, startRun, getJob,
         type CollectionPresetInfo, type SeasonalHolidayInfo } from '../api';
import type { JobResp } from '../types';
import * as YAML from 'js-yaml';
import CustomCollections from './CustomCollections';
import { useServerInfo } from '../serverCaps';

const TERMINAL = new Set(['ok', 'partial', 'error', 'refused']);

export default function CollectionsPanel() {
  const server = useServerInfo().name;
  const [presets, setPresets] = useState<CollectionPresetInfo[]>([]);
  const [active, setActive] = useState<string[]>([]);
  const [holidays, setHolidays] = useState<SeasonalHolidayInfo[]>([]);
  const [disabled, setDisabled] = useState<string[]>([]);
  const [query, setQuery] = useState<Record<string, string>>({});
  const [posterSource, setPosterSource] = useState<'generated' | 'kometa'>('generated');
  const [preview, setPreview] = useState<'generated' | 'kometa'>('generated');
  const [posterDesign, setPosterDesign] = useState(0);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  // Presets/seasonal collections only ever get built on a full (all-
  // libraries) plan/apply -- see engine.plan_builder._build_api_actions.
  // Nothing else in the app currently triggers that scope (per-library
  // apply, per-item apply, and even "all libraries" schedules all fan out
  // into one job PER library), so without this button the feature above is
  // unreachable regardless of which presets are ticked on.
  const [runJob, setRunJob] = useState<JobResp | null>(null);
  const [runAction, setRunAction] = useState<'plan' | 'apply' | 'collections' | null>(null);
  const [running, setRunning] = useState(false);
  const [runErr, setRunErr] = useState<string | null>(null);
  const timer = useRef<number | null>(null);

  useEffect(() => () => { if (timer.current) window.clearInterval(timer.current); }, []);

  function pollJob(jobId: string) {
    timer.current = window.setInterval(async () => {
      try {
        const j = await getJob(jobId);
        setRunJob(j);
        if (TERMINAL.has(j.status)) {
          if (timer.current) window.clearInterval(timer.current);
          setRunning(false);
        }
      } catch (e) {
        setRunErr((e as Error).message);
        if (timer.current) window.clearInterval(timer.current);
        setRunning(false);
      }
    }, 1500);
  }

  async function runAll(kind: 'plan' | 'apply' | 'collections') {
    setRunning(true); setRunErr(null); setRunAction(kind); setRunJob(null);
    try {
      const r = await startRun(kind); // no item/library -> full all-libraries scope
      pollJob(r.job_id);
    } catch (e) {
      setRunErr((e as Error).message);
      setRunning(false);
    }
  }

  const load = useCallback(async () => {
    try {
      const [catalog, c] = await Promise.all([getCollectionPresets(), getConfig()]);
      setPresets(catalog.presets);
      setHolidays(catalog.holidays ?? []);
      setPosterDesign(catalog.poster_design ?? 0);
      const aliases = catalog.aliases ?? {};
      setActive([...new Set(((c.parsed?.collection_presets as string[] | undefined) ?? [])
        .map((id) => aliases[id] ?? id))]);
      setDisabled((c.parsed?.seasonal_disabled as string[] | undefined) ?? []);
      setPosterSource(c.parsed?.collection_posters === 'kometa' ? 'kometa' : 'generated');
      setPreview(c.parsed?.collection_posters === 'kometa' ? 'kometa' : 'generated');
    } catch (e) {
      setErr((e as Error).message);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  function flash(m: string) { setMsg(m); setTimeout(() => setMsg(null), 3500); }

  async function save(key: 'collection_presets' | 'seasonal_disabled' | 'collection_posters',
                      next: string[] | string) {
    setBusy(true); setErr(null);
    try {
      const d = await getConfig();
      let doc: any;
      try { doc = (YAML.load(d.yaml) as any) ?? {}; } catch { doc = {}; }
      doc[key] = next;
      const text = YAML.dump(doc, { noRefs: true, lineWidth: -1 });
      await putConfig(text);
      if (typeof next === 'string') {
        setPosterSource(next as 'generated' | 'kometa');
        setPreview(next as 'generated' | 'kometa');
      }
      else (key === 'collection_presets' ? setActive : setDisabled)(next);
      flash('Saved');
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const toggle = (id: string) =>
    save('collection_presets', active.includes(id) ? active.filter((x) => x !== id) : [...active, id]);
  const toggleHoliday = (id: string) =>
    save('seasonal_disabled', disabled.includes(id) ? disabled.filter((x) => x !== id) : [...disabled, id]);
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const day = ([m, d]: [number, number]) => `${MONTHS[m - 1]} ${d}`;

  const seasonal = presets.filter((p) => p.kind === 'seasonal_adaptive');
  const charts = presets.filter((p) => p.kind === 'chart');
  const studios = presets.filter((p) => p.kind === 'studio');
  const franchises = presets.filter((p) => p.kind === 'franchise');
  const tvStatus = presets.filter((p) => p.kind === 'tv_status');
  const awards = presets.filter((p) => p.kind === 'award');
  const networks = presets.filter((p) => p.kind === 'network');

  // Long lists (studios, networks): a search box, and per-group sub-lists.
  // Plain render function, not a component, so the search box keeps focus on re-render.
  function picker(key: string, noun: string, items: CollectionPresetInfo[]) {
    const q = (query[key] ?? '').trim().toLowerCase();
    const on = (xs: CollectionPresetInfo[]) => xs.filter((p) => active.includes(p.id)).length;
    const sorted = [...items].sort((a, b) => a.label.localeCompare(b.label));
    const groups = [...new Set(items.map((p) => p.group ?? ''))];
    return (
      <details className="collection-holidays">
        <summary>Choose {noun} ({on(items)} of {items.length} on)</summary>
        <input
          type="search" className="config-input collection-picker-search"
          placeholder={`Search ${noun}…`} aria-label={`Search ${noun}`}
          value={query[key] ?? ''} onChange={(e) => setQuery({ ...query, [key]: e.target.value })}
        />
        {q || groups.length < 2 ? (
          <div className="collection-preset-list">
            {sorted.filter((p) => p.label.toLowerCase().includes(q)).map((p) => <Row key={p.id} p={p} />)}
          </div>
        ) : groups.map((g) => {
          const inGroup = sorted.filter((p) => (p.group ?? '') === g);
          return (
            <details key={g} className="collection-picker-group">
              <summary>{g} ({on(inGroup)} of {inGroup.length} on)</summary>
              <div className="collection-preset-list">
                {inGroup.map((p) => <Row key={p.id} p={p} />)}
              </div>
            </details>
          );
        })}
      </details>
    );
  }

  // Poster preview (lazy: rows inside a closed <details> are not fetched).
  function thumb(query: string) {
    return (
      <img className="collection-preset-thumb" alt="" loading="lazy" width={60} height={90}
           src={`/api/collection-presets/poster?${query}&source=${preview}&w=240&v=${posterDesign}`} />
    );
  }

  function Row({ p }: { p: CollectionPresetInfo }) {
    return (
      <label className="collection-preset-row">
        <input
          type="checkbox" disabled={busy} checked={active.includes(p.id)}
          onChange={() => void toggle(p.id)}
        />
        <div>
          <div className="collection-preset-label">{p.label}</div>
          <div className="field-hint muted">{p.description}</div>
        </div>
        {p.kind !== 'franchise' && p.kind !== 'seasonal_adaptive' && thumb(`preset=${encodeURIComponent(p.id)}`)}
      </label>
    );
  }

  return (
    <div className="collections-panel">
      <h3>Collections</h3>
      <p className="field-hint muted" style={{ marginTop: 0 }}>
        Built-in preset collections, created and kept in sync in {server} via the {server} API
        (no collection.nfo). Tick any number on at once.
      </p>

      <h4>Posters</h4>
      <p className="field-hint muted">
        Default posters for these collections. Finmeta's own are title cards; studios get their TMDb
        logo and networks Kometa's transparent network logo on a colour fade, franchises TMDb's poster. Kometa's are the ready-made posters from
        Kometa-Team/Default-Images on GitHub, downloaded by this server when a collection needs
        one; where Kometa has none, Finmeta's own is used. Switching redraws the posters Finmeta
        set on the next run — a poster you uploaded yourself is never replaced.
      </p>
      <div className="collection-preset-list">
        {([['generated', "Finmeta's own"], ['kometa', 'Kometa posters (downloaded)']] as const).map(([v, label]) => (
          <label key={v} className="collection-preset-row">
            <input type="radio" name="collection-posters" disabled={busy} checked={posterSource === v}
                   onChange={() => void save('collection_posters', v)} />
            <div className="collection-preset-label">{label}</div>
          </label>
        ))}
      </div>
      <div className="run-controls">
        <span className="field-hint muted">Preview posters below as:</span>
        {([['generated', "Finmeta's own"], ['kometa', 'Kometa']] as const).map(([v, label]) => (
          <button key={v} type="button" className={`btn${preview === v ? ' btn-primary' : ''}`}
                  aria-pressed={preview === v} onClick={() => setPreview(v)}>{label}</button>
        ))}
      </div>
      <p className="field-hint muted">
        Previews only — hover a thumbnail to enlarge.
      </p>

      <h4>Seasonal</h4>
      <p className="field-hint muted">
        One toggle drives a whole calendar of holidays — each becomes its own {server} collection,
        only during its own window, removed automatically outside it and recreated next time.
      </p>
      <div className="collection-preset-list">
        {seasonal.map((p) => <Row key={p.id} p={p} />)}
      </div>
      {holidays.length > 0 && (
        <details className="collection-holidays">
          <summary>
            Choose holidays ({holidays.length - holidays.filter((h) => disabled.includes(h.id)).length} of {holidays.length} on)
          </summary>
          <p className="field-hint muted">
            Unticking a holiday removes its {server} collection on the next full apply.
            Marked * = Finmeta's own TMDb-keyword match (Kometa uses IMDb lists for these, which
            IMDb blocks for servers), so expect a few odd picks.
          </p>
          {holidays.map((h) => (
            <label key={h.id} className="collection-preset-row">
              <input type="checkbox" disabled={busy || !active.includes('adaptive_seasonal')}
                     checked={!disabled.includes(h.id)} onChange={() => void toggleHoliday(h.id)} />
              <div>
                <div className="collection-preset-label">
                  {h.label}{h.kometa_source ? '' : ' *'}{' '}
                  <span className="muted">{day(h.start)} – {day(h.end)}</span>
                </div>
                <div className="field-hint muted">{h.source}</div>
              </div>
              {thumb(`holiday=${encodeURIComponent(h.id)}`)}
            </label>
          ))}
        </details>
      )}

      <h4>Charts</h4>
      <p className="field-hint muted">Always kept in sync.</p>
      <div className="collection-preset-list">
        {charts.map((p) => <Row key={p.id} p={p} />)}
      </div>

      <h4>Franchises</h4>
      <div className="collection-preset-list">
        {franchises.map((p) => <Row key={p.id} p={p} />)}
      </div>

      <h4>TV status</h4>
      <p className="field-hint muted">
        Built from the same Sonarr status as the TV status overlay. Each gets its own poster.
      </p>
      <div className="collection-preset-list">
        {tvStatus.map((p) => <Row key={p.id} p={p} />)}
      </div>

      <h4>Awards</h4>
      <p className="field-hint muted">
        Award winners from Wikidata (no key needed), matched to your movies by TMDb id — your
        library is never sent anywhere. Only awards with complete data there are offered.
      </p>
      <details className="collection-holidays">
        <summary>
          Choose awards ({awards.filter((p) => active.includes(p.id)).length} of {awards.length} on)
        </summary>
        <div className="collection-preset-list">
          {awards.map((p) => <Row key={p.id} p={p} />)}
        </div>
      </details>

      <h4>Studios</h4>
      <p className="field-hint muted">
        Matched on TMDb's production companies for each title, movies and shows alike —
        new releases join on the next full apply. Each gets the studio's logo as its poster;
        upload your own on the In {server} tab (Poster…) and Finmeta keeps it.
      </p>
      {picker('studios', 'studios', studios)}

      <h4>Networks</h4>
      <p className="field-hint muted">
        TV shows by the channel or streaming service that airs them (TMDb's networks), e.g.
        The CW, AMC, NRK1. Grouped by region; search finds any of them.
      </p>
      {picker('networks', 'networks', networks)}

      <CustomCollections />

      {presets.length === 0 && !err && (
        <p className="field-hint muted">Loading preset catalog…</p>
      )}
      {msg && <div className="field-msg ok">{msg}</div>}
      {err && <div className="field-msg err">{err}</div>}

      <h4>Run now</h4>
      <p className="field-hint muted">
        Presets, and full sync of your own collections, only happen on a full, all-libraries
        run — not a single-library or single-item one (those only add to your collections).
        <strong> Update collections only</strong> skips all artwork, NFO and overlay work, so it is
        much faster than a full apply; titles already looked up come from the TMDb cache and only
        changed members are added or removed. Schedule it under Automation (action
        "collections only").
      </p>
      <div className="run-controls">
        <button className="btn btn-primary" disabled={running} onClick={() => void runAll('collections')}>
          {running && runAction === 'collections' ? 'Updating collections…' : 'Update collections only'}
        </button>
        <button className="btn" disabled={running} onClick={() => void runAll('plan')}>
          {running && runAction === 'plan' ? 'Planning…' : 'Plan (all libraries)'}
        </button>
        <button className="btn btn-primary" disabled={running} onClick={() => void runAll('apply')}>
          {running && runAction === 'apply' ? 'Applying…' : 'Apply (all libraries)'}
        </button>
      </div>
      {runErr && <div className="field-msg err">{runErr}</div>}
      {runJob && (
        <p className="field-hint muted">
          {runJob.status}
          {TERMINAL.has(runJob.status) &&
            ` — files written: ${runJob.files_written}, unchanged: ${runJob.files_unchanged}, api calls: ${runJob.api_calls}`}
        </p>
      )}
    </div>
  );
}
