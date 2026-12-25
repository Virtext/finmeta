import { useState } from 'react';
import type { ArtworkWhy, PlanResp } from '../types';

/** One plain sentence for why an image won (plan meta `why`, 2.4). */
function reasonText(w: ArtworkWhy): string {
  switch (w.reason) {
    case 'locked': return 'Locked: kept from an earlier apply, no new search.';
    case 'override': return 'Picked by hand in the candidate picker.';
    case 'random_top_n':
      return `Rotation among the top ${w.top_n ?? '?'} of ${w.of ?? '?'} candidates`
        + (w.reshuffles ? ` (reshuffled ${w.reshuffles}×)` : '') + '.';
    case 'best_rated':
      return `Best rated of ${w.of ?? '?'} candidates`
        + (w.rank && w.rank > 1 ? ` (rank ${w.rank} in source/language order)` : '') + '.';
    default: return w.reason;
  }
}

function details(w: ArtworkWhy): string {
  const parts = [w.source];
  parts.push(w.lang ? `language ${w.lang}` : 'textless');
  if (w.width && w.height) parts.push(`${w.width}×${w.height}`);
  if (w.source === 'tmdb' && w.score) parts.push(`TMDb vote ${w.score.toFixed(1)}`);
  return parts.join(' · ');
}

/**
 * 2.4 "Explain this title": which source won, why each image was chosen and
 * which overlay rules hit -- read straight from the item's plan, so it shows
 * exactly what the next apply will do.
 */
export default function ExplainPanel({ plan }: { plan: PlanResp }) {
  const [open, setOpen] = useState(false);
  const ip = plan.plan;
  const art = ip.files.filter((f) => f.meta?.why);
  const overlay = ip.files.find((f) => f.meta?.overlay)?.meta?.overlay;
  const nfo = ip.files.find((f) => f.kind === 'metadata');
  const ratings = Object.entries(ip.ratings ?? {});
  return (
    <div className="explain-panel">
      <h4>
        <button className="btn btn-ghost" onClick={() => setOpen(!open)}>
          {open ? '▾' : '▸'} Explain this title
        </button>
      </h4>
      {open && (
        <table className="meta-table">
          <tbody>
            <tr>
              <td className="meta-kind">Match</td>
              <td>
                {ip.tmdb_id
                  ? <>TMDb #{ip.tmdb_id}, {ip.matched_by === 'manual' ? 'picked by you with Fix match'
                    : ip.matched_by === 'provider_id'
                    ? "from the server's own TMDb/IMDb id"
                    : 'by title and year (no provider id on the server)'}</>
                  : 'Not matched to TMDb.'}
                {ip.library && <div className="muted">Library rules: {ip.library}</div>}
              </td>
            </tr>
            <tr>
              <td className="meta-kind">Metadata (NFO)</td>
              <td>
                {nfo
                  ? 'Written by Finmeta from TMDb; locked fields (below) keep their own value.'
                  : 'Not written: NFO writing is off for this library, or another tool owns the NFO.'}
              </td>
            </tr>
            {art.map((f) => (
              <tr key={f.target_path}>
                <td className="meta-kind">{f.kind}</td>
                <td>
                  {reasonText(f.meta!.why!)}
                  <div className="muted">{details(f.meta!.why!)}</div>
                </td>
              </tr>
            ))}
            {ratings.length > 0 && (
              <tr>
                <td className="meta-kind">Ratings</td>
                <td>
                  {ratings.map(([k, v]) => (
                    <div key={k}>
                      {k}: {v ?? '—'}{' '}
                      <span className="muted">
                        {ip.rating_sources?.[k] ? `from ${ip.rating_sources[k]}` : 'no enabled source had a value'}
                      </span>
                    </div>
                  ))}
                </td>
              </tr>
            )}
            <tr>
              <td className="meta-kind">Overlay</td>
              <td>
                {overlay ? (
                  <>
                    Elements: {overlay.elements.join(', ') || '—'}
                    {Object.keys(overlay.detected).length > 0 && (
                      <div className="muted">
                        Detected: {Object.entries(overlay.detected).map(([k, v]) => `${k} ${v}`).join(' · ')}
                      </div>
                    )}
                    {Object.keys(overlay.values).length > 0 && (
                      <div className="muted">
                        Drawn with: {Object.entries(overlay.values).map(([k, v]) => `${k}=${v}`).join(' · ')}
                      </div>
                    )}
                  </>
                ) : 'No overlay on this poster (no active profile elements, or overlay skipped).'}
              </td>
            </tr>
          </tbody>
        </table>
      )}
    </div>
  );
}
