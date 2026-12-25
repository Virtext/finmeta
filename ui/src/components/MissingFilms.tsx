// Films missing from a TMDb film collection the library already has a part of. Ticked films
// can be added to Radarr, or searched for there; nothing else is written.
import { useEffect, useRef, useState } from 'react';
import {
  addFilmToRadarr, getConfig, getFranchises, getFranchiseFilms, getRadarrTargets,
  type Franchise, type FranchiseFilm, type RadarrTarget,
} from '../api';
import { Badge, Button, Dialog, EmptyState, ErrorState, Select, Skeleton, Table } from '../ui';

const films = (n: number) => `${n} ${n === 1 ? 'film' : 'films'}`;
const outDate = (f: FranchiseFilm) => (f.release_date
  ? new Date(`${f.release_date}T00:00`).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
  : 'no date yet');

export default function MissingFilms() {
  const [collections, setCollections] = useState<Franchise[] | null>(null);
  const [unknown, setUnknown] = useState(0);
  const [listed, setListed] = useState<Record<number, FranchiseFilm[]>>({});  // TMDb's films per collection
  const [updating, setUpdating] = useState(true);
  const [upcoming, setUpcoming] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const [radarrs, setRadarrs] = useState<RadarrTarget[] | null>(null);  // null = no answer yet
  const [dryRun, setDryRun] = useState(false);
  const [radarrErr, setRadarrErr] = useState<string | null>(null);
  const [pickedName, setName] = useState('');
  const [pickedProfile, setProfile] = useState('');
  const [pickedFolder, setFolder] = useState('');
  const [search, setSearch] = useState(false);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  // Per "radarr/film": what this page did, as an answer asked for earlier lacks it.
  const [sent, setSent] = useState<Record<string, 'added' | 'searching'>>({});
  const [open, setOpen] = useState<Set<number>>(new Set());  // collections showing the films you have
  const [urls, setUrls] = useState<Record<string, string>>({});  // Radarr's own address, for links
  const [failed, setFailed] = useState<Record<number, string>>({});
  const [confirm, setConfirm] = useState(false);
  const [progress, setProgress] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const live = useRef(true);

  useEffect(() => {
    live.current = true;
    let mine = true;
    // Both first show what was kept from last time, then ask again.
    const askRadarr = async (last: boolean): Promise<void> => {
      const r = await getRadarrTargets(last);
      if (!mine) return;
      setRadarrs(r.radarrs); setDryRun(r.dry_run);
      if (r.kept) await askRadarr(false);
    };
    getConfig()
      .then((r) => { if (mine) setUrls(Object.fromEntries((r.parsed?.media_apps?.radarr ?? []).map((i: any) => [i.name, i.url]))); })
      .catch(() => {});  // only the links are missing then
    askRadarr(true).catch((e) => { if (mine) setRadarrErr((e as Error).message); });
    void (async () => {
      try {
        const show = (r: Awaited<ReturnType<typeof getFranchises>>) => {
          setCollections(r.franchises); setUnknown(r.unknown);
          setListed((m) => ({ ...m, ...Object.fromEntries(r.franchises.flatMap((c) => (c.films ? [[c.id, c.films]] : []))) }));
        };
        let r = await getFranchises(true);
        if (!mine) return;
        show(r);
        if (r.kept) {
          r = await getFranchises(false);
          if (!mine) return;
          show(r);
        }
        // The rest one at a time: TMDb limits requests, and answers are kept for a week.
        for (const c of r.franchises.filter((x) => !x.films)) {
          const { films: all } = await getFranchiseFilms(c.id);
          if (!mine) return;
          setListed((m) => ({ ...m, [c.id]: all }));
        }
      } catch (e) {
        if (mine) setErr((e as Error).message);
      } finally {
        if (mine) setUpdating(false);
      }
    })();
    return () => { mine = false; live.current = false; };
  }, []);

  if (collections === null && !err) return <Skeleton height={120} />;

  // What was chosen if this Radarr still has it, else its first.
  const radarr = radarrs?.find((r) => r.name === pickedName) ?? radarrs?.[0];
  const name = radarr?.name ?? '';
  const profile = String((radarr?.profiles.find((p) => String(p.id) === pickedProfile) ?? radarr?.profiles[0])?.id ?? '');
  const folder = (radarr?.folders.includes(pickedFolder) ? pickedFolder : radarr?.folders[0]) ?? '';
  const ready = !!radarr && !radarr.error && !!profile && !!folder;
  const radarrIds = new Set(radarr?.tmdb_ids);
  const inRadarr = (f: FranchiseFilm) => radarrIds.has(f.id) || !!sent[`${name}/${f.id}`];
  const file = (f: FranchiseFilm) => radarr?.files?.[f.id];
  const searching = (f: FranchiseFilm) => sent[`${name}/${f.id}`] === 'searching';
  /** Radarr has it in its list, it is out, and it is not downloaded: only a search helps. */
  const lacks = (f: FranchiseFilm) => inRadarr(f) && !searching(f) && f.released && file(f) === undefined;
  // Counted in TMDb's list of the collection: a film can name a collection whose list lacks it.
  const rows = (collections ?? []).filter((c) => listed[c.id]).map((c) => {
    const owned = new Set(c.owned);
    const missing = listed[c.id].filter((f) => !owned.has(f.id));
    return { collection: c, missing, have: listed[c.id].length - missing.length };
  });
  const checked = rows.length;
  const shown = rows
    .map((r) => ({ ...r, missing: r.missing.filter((f) => upcoming || f.released) }))
    .filter((r) => r.missing.length);
  const later = rows.flatMap((r) => r.missing).filter((f) => !f.released).length;
  const free = (fs: FranchiseFilm[]) => fs.filter((f) => !inRadarr(f) || (search && lacks(f)));
  const all = free(shown.flatMap((r) => r.missing));
  const chosen = all.filter((f) => picked.has(f.id));  // only what is on screen is ever added
  const again = chosen.filter(inRadarr).length;  // already in Radarr: searched for, not added
  const fresh = chosen.length - again;
  const action = !again ? `Add ${films(fresh)} to Radarr`
    : !fresh ? `Search for ${films(again)} in Radarr` : `Add ${films(fresh)} and search for ${films(again)}`;
  const notOut = chosen.filter((f) => !f.released).length;
  const lacking = shown.flatMap((r) => r.missing).filter(lacks).length;
  const total = collections?.length ?? 0;

  /** A tick box for one film, a whole collection or everything. */
  const tick = (fs: FranchiseFilm[], label: string) => {
    const n = fs.filter((f) => picked.has(f.id)).length;
    return (
      <input type="checkbox" aria-label={label} disabled={adding || !fs.length} checked={!!fs.length && n === fs.length}
             ref={(el) => { if (el) el.indeterminate = n > 0 && n < fs.length; }}
             onChange={() => setPicked((p) => {
               const next = new Set(p);
               fs.forEach((f) => (n === fs.length ? next.delete(f.id) : next.add(f.id)));
               return next;
             })} />
    );
  };

  const title = (f: FranchiseFilm) => (
    <>
      <a href={`https://www.themoviedb.org/movie/${f.id}`} target="_blank" rel="noreferrer">{f.title}</a>
      {f.released && <span className="muted"> ({f.release_date.slice(0, 4)})</span>}
    </>
  );
  /** Radarr's page for a film: it uses the TMDb number. */
  const link = (f: FranchiseFilm) => inRadarr(f) && urls[name] && (
    <>{' '}<a href={`${urls[name].replace(/\/+$/, '')}/movie/${f.id}`} target="_blank" rel="noreferrer" aria-label={`Open ${f.title} in Radarr`}>Open in Radarr ↗</a></>
  );

  // One at a time, so a film Radarr refuses is named and the rest still go.
  async function add() {
    setConfirm(false); setAdding(true); setFailed({});
    let done = 0; let found = 0; let bad = 0;
    for (const f of chosen) {
      setProgress(`Sending ${done + found + bad + 1} of ${chosen.length}…`);
      try {
        const r = await addFilmToRadarr({ radarr: name, tmdb_id: f.id, quality_profile_id: Number(profile), folder, search });
        if (r.searching) found += 1; else done += 1;
        setSent((s) => ({ ...s, [`${name}/${f.id}`]: r.searching || (r.added && search) ? 'searching' : 'added' }));
        setPicked((p) => { const next = new Set(p); next.delete(f.id); return next; });
      } catch (e) {
        bad += 1;
        setFailed((x) => ({ ...x, [f.id]: (e as Error).message }));
      }
      if (!live.current) return;
    }
    setProgress([!found || done ? `${films(done)} added to Radarr` : '', found ? `searching for ${films(found)}` : '',
      bad ? `${bad} failed (see the list)` : ''].filter(Boolean).join(', '));
    setAdding(false);
  }

  return (
    <div>
      <p className="field-hint muted">
        Film collections on TMDb that you have at least one film of in a managed movie library, and the films
        you do not have. Press the number to see the ones you have. Tick films to add them to Radarr: nothing
        happens until you confirm.
      </p>
      {err && <ErrorState title="Could not check every collection" description={err} />}
      {unknown > 0 && (
        <p className="field-hint muted">
          {unknown} {unknown === 1 ? 'film is' : 'films are'} not included, because no run has looked them
          up on TMDb in the last week. Run a plan over all libraries to include them.
        </p>
      )}
      <div className="run-controls">
        <label>
          <input type="checkbox" checked={upcoming} disabled={adding} onChange={(e) => setUpcoming(e.target.checked)} />
          {' '}Also show films that are not out yet{later > 0 && ` (${later})`}
        </label>
        <span className="field-hint muted" role="status">
          {checked < total ? `Checked ${checked} of ${total} collections…` : `${total} collections checked`}
          {checked === total && updating && ' last time, checking again…'}
        </span>
      </div>
      {!radarr && (
        <p className="field-hint muted">
          {radarrErr ? `Could not ask Radarr: ${radarrErr}`
            : !radarrs ? 'Asking Radarr which films it has…'
            : 'To add films from here, add your Radarr and its key under Settings → Local services.'}
        </p>
      )}
      {radarrs && radarr && (
        <>
          <div className="run-controls" style={{ alignItems: 'flex-end' }}>
            {radarrs.length > 1 && (
              <Select label="Radarr" value={name} disabled={adding}
                      onChange={(e) => { setFailed({}); setName(e.target.value); setProfile(''); setFolder(''); }}
                      options={radarrs.map((r) => ({ value: r.name, label: r.name }))} />
            )}
            <Select label="Quality" value={profile} disabled={adding} onChange={(e) => setProfile(e.target.value)}
                    options={radarr.profiles.map((p) => ({ value: String(p.id), label: p.name }))} />
            <Select label="Folder" value={folder} disabled={adding} onChange={(e) => setFolder(e.target.value)}
                    options={radarr.folders.map((f) => ({ value: f, label: f }))} />
            <Button variant="primary" style={{ marginBottom: 11 }} loading={adding} disabled={!ready || dryRun || !chosen.length}
                    onClick={() => setConfirm(true)}>
              {chosen.length ? action : 'Add to Radarr'}
            </Button>
          </div>
          {radarr.error && <p className="error">{radarr.error}</p>}
          {dryRun && <p className="field-hint muted">dry_run is on, so nothing can be added. Turn it off in Settings.</p>}
          <div className="run-controls">
            <label>{tick(all, 'Select all')} Select all ({all.length})</label>
            <label>
              <input type="checkbox" checked={search} disabled={adding} onChange={(e) => setSearch(e.target.checked)} />
              {' '}Start searching right away
            </label>
            {notOut > 0 && <Badge tone="warn">{notOut} of {chosen.length} selected not out yet</Badge>}
            <span role="status">{progress}</span>
          </div>
          {!search && lacking > 0 && (
            <p className="field-hint muted">
              {films(lacking)} {lacking === 1 ? 'is' : 'are'} in Radarr's list but not downloaded. Turn on
              “Start searching right away” to tick {lacking === 1 ? 'it' : 'them'} too.
            </p>
          )}
        </>
      )}
      {shown.length > 0 && (
        <Table
          rows={shown}
          rowKey={(r) => String(r.collection.id)}
          columns={[
            {
              key: 'collection', header: 'Collection', render: (r) => (radarr
                ? <label>{tick(free(r.missing), `Select all missing in ${r.collection.name}`)} {r.collection.name}</label>
                : r.collection.name),
            },
            { key: 'have', header: 'You have', render: (r) => (
              <Button size="sm" variant="ghost" aria-expanded={open.has(r.collection.id)}
                      aria-label={`${r.have} of ${r.have + r.missing.length} films in ${r.collection.name}, show the ones you have`}
                      onClick={() => setOpen((o) => {
                        const next = new Set(o);
                        if (!next.delete(r.collection.id)) next.add(r.collection.id);
                        return next;
                      })}>
                {open.has(r.collection.id) ? '▾' : '▸'} {r.have} of {r.have + r.missing.length}
              </Button>
            ) },
            {
              key: 'missing', header: 'Missing', render: (r) => <>
                {r.missing.map((f) => (
                  <div key={f.id} style={{ marginBottom: 4 }}>
                    {radarr && <>{tick(free([f]), `Select ${f.title}`)}{' '}</>}
                    {title(f)}
                    {!f.released && <>{' '}<Badge tone="warn">Not out yet · {outDate(f)}</Badge></>}
                    {searching(f) ? <>{' '}<Badge tone="ok">Radarr is searching</Badge></>
                      : lacks(f) ? <>{' '}<Badge tone="danger">In Radarr, missing</Badge></>
                        : inRadarr(f) && <>{' '}<Badge tone="ok">{file(f) === undefined ? 'In Radarr' : 'Downloaded in Radarr, not in your library'}</Badge></>}
                    {link(f)}
                    {failed[f.id] && <div className="error">{failed[f.id]}</div>}
                  </div>
                ))}
                {open.has(r.collection.id) && (
                  <div style={{ marginTop: 10 }}>
                    <strong>You have</strong>
                    {listed[r.collection.id].filter((f) => r.collection.owned.includes(f.id)).map((f) => (
                      <div key={f.id} style={{ marginTop: 4 }}>
                        {title(f)}
                        {radarr && (
                          <span className="muted">
                            {' · '}{!inRadarr(f) ? 'not in Radarr' : file(f) === undefined ? 'Radarr has no file for it' : file(f) || 'downloaded in Radarr'}
                          </span>
                        )}
                        {link(f)}
                      </div>
                    ))}
                  </div>
                )}
              </>,
            },
          ]}
        />
      )}
      {!err && checked === total && shown.length === 0 && (
        <EmptyState icon="collections" title="Nothing missing" description={later
          ? `You have every film that is out. ${films(later)} not out yet: tick the box above to see ${later === 1 ? 'it' : 'them'}.`
          : 'Every collection you have a film of is complete.'} />
      )}
      <Dialog
        open={confirm}
        onClose={() => setConfirm(false)}
        title={`${action}?`}
        actions={<>
          <Button onClick={() => setConfirm(false)}>Cancel</Button>
          <Button variant="primary" onClick={() => void add()}>
            {!again ? `Add ${films(fresh)}` : !fresh ? 'Search now' : 'Add and search'}
          </Button>
        </>}
      >
        {again > 0 && (
          <p>
            {films(again)} {again === 1 ? 'is' : 'are'} already in {name}. Radarr searches now, with the quality set there, and
            downloads what it finds.
          </p>
        )}
        {fresh > 0 && <p>
          New in {name}: quality {radarr?.profiles.find((p) => String(p.id) === profile)?.name}, folder {folder}.{' '}
          {search ? 'Radarr starts searching for them right away, and downloads what it finds.'
            : 'Radarr does not search now, but it watches for new releases of them and downloads those.'}
        </p>}
        {notOut > 0 && <p><Badge tone="warn">{notOut} not out yet</Badge> Radarr waits until they are released.</p>}
        <ul style={{ maxHeight: 200, overflow: 'auto' }}>
          {chosen.map((f) => <li key={f.id}>{f.title}{!f.released && ` (not out yet, ${outDate(f)})`}</li>)}
        </ul>
      </Dialog>
    </div>
  );
}
