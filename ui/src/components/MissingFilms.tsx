// Films missing from a series the library already has a part of. Read-only.
import { useEffect, useState } from 'react';
import { getFranchises, getFranchiseFilms, type Franchise, type FranchiseFilm } from '../api';
import { EmptyState, ErrorState, Skeleton, Table } from '../ui';

interface Row { series: Franchise; missing: FranchiseFilm[]; }

export default function MissingFilms() {
  const [series, setSeries] = useState<Franchise[] | null>(null);
  const [unknown, setUnknown] = useState(0);
  const [rows, setRows] = useState<Row[]>([]);
  const [checked, setChecked] = useState(0);
  const [upcoming, setUpcoming] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void (async () => {
      try {
        const r = await getFranchises();
        if (!live) return;
        setSeries(r.franchises); setUnknown(r.unknown);
        // One at a time: TMDb limits requests, and answers are kept for a week.
        for (const s of r.franchises) {
          const { films } = await getFranchiseFilms(s.id);
          if (!live) return;
          const missing = films.filter((f) => !s.owned.includes(f.id));
          if (missing.length) setRows((rs) => [...rs, { series: s, missing }]);
          setChecked((n) => n + 1);
        }
      } catch (e) {
        if (live) setErr((e as Error).message);
      }
    })();
    return () => { live = false; };
  }, []);

  if (series === null && !err) return <Skeleton height={120} />;

  const shown = rows
    .map((r) => ({ ...r, missing: r.missing.filter((f) => upcoming || f.released) }))
    .filter((r) => r.missing.length);
  const total = series?.length ?? 0;

  return (
    <div>
      <p className="field-hint muted">
        Film series you have at least one film of in a managed movie library, and the films from TMDb you
        do not have. This page only shows them: nothing is downloaded or changed.
      </p>
      {err && <ErrorState title="Could not check every series" description={err} />}
      {unknown > 0 && (
        <p className="field-hint muted">
          {unknown} {unknown === 1 ? 'film is' : 'films are'} not included, because no run has looked them
          up on TMDb in the last week. Run a plan over all libraries to include them.
        </p>
      )}
      <div className="run-controls">
        <label>
          <input type="checkbox" checked={upcoming} onChange={(e) => setUpcoming(e.target.checked)} />
          {' '}Also show films that are not out yet
        </label>
        <span className="field-hint muted" role="status">
          {checked < total ? `Checked ${checked} of ${total} series…` : `${total} series checked`}
        </span>
      </div>
      {shown.length > 0 && (
        <Table
          rows={shown}
          rowKey={(r) => String(r.series.id)}
          columns={[
            { key: 'series', header: 'Series', render: (r) => r.series.name },
            { key: 'have', header: 'You have', render: (r) => r.series.owned.length },
            {
              key: 'missing', header: 'Missing', render: (r) => r.missing.map((f) => (
                <div key={f.id}>
                  <a href={`https://www.themoviedb.org/movie/${f.id}`} target="_blank" rel="noreferrer">{f.title}</a>
                  {' '}<span className="muted">({f.release_date.slice(0, 4) || 'no date'})</span>
                </div>
              )),
            },
          ]}
        />
      )}
      {!err && checked === total && shown.length === 0 && (
        <EmptyState icon="collections" title="Nothing missing" description="Every series you have a film of is complete." />
      )}
    </div>
  );
}
