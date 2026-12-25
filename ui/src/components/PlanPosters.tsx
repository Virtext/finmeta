// Before and after: the first posters a saved plan would change.
import { useEffect, useState } from 'react';
import { getPlanPosters, itemImageUrl, overlayProxyUrl, proxyUrl, type PlanPosters as Resp } from '../api';

const PAGE = 12;

export default function PlanPosters({ runId }: { runId: string }) {
  const [limit, setLimit] = useState(PAGE);
  const [data, setData] = useState<Resp | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    getPlanPosters(runId, limit).then((r) => { if (live) setData(r); })
      .catch((e) => { if (live) setErr((e as Error).message); });
    return () => { live = false; };
  }, [runId, limit]);

  if (err) return <div className="field-msg err">{err}</div>;
  if (!data) return <span className="muted">Loading posters…</span>;
  if (!data.total) return <span className="muted">This plan changes no posters.</span>;
  return (
    <div>
      <p className="muted">
        {data.total} poster{data.total === 1 ? '' : 's'} would change. Left is the poster on the server now,
        right is the one in the plan. An apply makes a new plan first, so a pick can differ if a source changed.
      </p>
      <div className="plan-posters">
        {data.posters.map((p) => (
          <figure key={p.item_id}>
            <div>
              {/* the hash keeps an older cached "now" from showing after an apply */}
              <img src={itemImageUrl(p.item_id, 'poster', 320, p.sha256)} alt={`${p.name}, now`} loading="lazy"
                   onError={(e) => { e.currentTarget.style.visibility = 'hidden'; }} />
              <img src={overlayProxyUrl(p.sha256)} alt={`${p.name}, in the plan`} loading="lazy"
                   onError={(e) => {
                     const plain = proxyUrl('poster', p.source_ref);
                     if (!e.currentTarget.src.endsWith(plain)) e.currentTarget.src = plain;
                   }} />
            </div>
            <figcaption>{p.name}</figcaption>
          </figure>
        ))}
      </div>
      {data.posters.length < data.total && limit < 60 && (
        <button className="btn" onClick={() => setLimit(limit + PAGE)}>Show more</button>
      )}
    </div>
  );
}
