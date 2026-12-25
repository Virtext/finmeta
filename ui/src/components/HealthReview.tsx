// The assistant judges the findings that have no plain fix and makes a list with reasons.
// Nothing changes before the user approves; approval uses the same calls as Fix match, Fix and Ignore.
import { useEffect, useRef, useState } from 'react';
import {
  bulkRun, fixFindingsBatched, fixMatch, getConfig, ignoreFindings, proxyUrl, reviewFindings, type ReviewDecision,
} from '../api';
import type { ScanFinding } from '../types';

type State = 'used' | 'applying' | 'fixing' | 'no_better' | 'hidden';
type Row = ReviewDecision & { key: string; findings: ScanFinding[]; on: boolean; state?: State };

const GROUPS: [ReviewDecision['do'], string, string][] = [
  ['match', 'Right title', 'Saved the same way as Fix match.'],
  ['fix', 'Look for a better image', 'Finmeta tries another image and applies the title.'],
  ['ignore', 'Hide', 'Nothing to gain. Later scans will not report these again.'],
  ['advice', 'For you to decide', 'Advice only. Finmeta does nothing with these.'],
];
const DONE: Record<State, string> = {
  used: 'Match saved', applying: 'Apply started', fixing: 'Fix started', no_better: 'No larger image found', hidden: 'Hidden',
};
// A re-read seldom settles a file name that promises something else, so that one is judged too.
const judgeable = (f: ScanFinding) => !!f.item_id && !f.fixed_at
  && (['external', 'none', 'candidate_picker'].includes(f.fix_kind) || f.check_code === 'media.format_mismatch');

export default function HealthReview({ scanId, load, dryRun, describe, onOpen, onChanged }: {
  scanId: string; load: () => Promise<ScanFinding[]>; dryRun: boolean;
  describe: (f: ScanFinding) => string;
  onOpen?: (itemId: string, itemName: string, library: string) => void; onChanged: () => void;
}) {
  const [on, setOn] = useState<boolean | null>(null);
  const [progress, setProgress] = useState<string | null>(null);
  const [summary, setSummary] = useState<string | null>(null);
  const [rows, setRows] = useState<Row[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const stop = useRef(false);
  const judged = useRef(new Set<number>());   // so that starting again goes on where it stopped

  useEffect(() => {
    stop.current = false;
    getConfig().then((c) => {
      const a = c.parsed?.assistant;
      if (a?.enabled && a.url && a.model) setOn(!!a.suggest_matches);
    }).catch(() => { /* the rest of Health works without it */ });
    return () => { stop.current = true; };
  }, []);

  async function run() {
    stop.current = false;
    setErr(null); setSummary(null); setProgress('Starting…');
    let asked = 0, failed = 0, inARow = 0;
    try {
      const byItem = new Map<string, ScanFinding[]>();
      for (const f of await load()) {
        if (judgeable(f) && !judged.current.has(f.id)) byItem.set(f.item_id!, [...(byItem.get(f.item_id!) ?? []), f]);
      }
      for (const all of byItem.values()) {
        if (stop.current) break;
        const findings = all.slice(0, 20);     // the most one request takes; the rest come the next time
        setProgress(`Title ${++asked} of ${byItem.size}…`);
        try {
          const { decisions } = await reviewFindings(scanId, findings.map((f) => f.id));
          inARow = 0;
          findings.forEach((f) => judged.current.add(f.id));
          setRows((rs) => [...rs, ...decisions.map((d) => ({
            ...d, key: d.finding_ids.join('-'), findings: findings.filter((f) => d.finding_ids.includes(f.id)),
            on: d.sure && d.do !== 'advice' && !(d.do === 'fix' && dryRun),
          }))]);
        } catch (e) {
          failed++;
          setErr(`${findings[0].item_name}: ${(e as Error).message}`);
          if (++inARow === 3) break;   // the model is down: do not go through the whole list
        }
      }
      setSummary(byItem.size ? `Looked at ${asked} of ${byItem.size}.${failed ? ` ${failed} failed.` : ''}`
        : 'Nothing more here needs a judgement.');
    } catch (e) {
      setErr((e as Error).message);
    }
    setProgress(null);
  }

  const mark = (done: Row[], state: State) => {
    const keys = new Set(done.map((r) => r.key));
    setRows((rs) => rs.map((r) => (keys.has(r.key) ? { ...r, state, on: false } : r)));
  };

  async function work(what: () => Promise<void>) {
    setBusy(true); setErr(null);
    try { await what(); } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  }

  const approve = (list: Row[]) => work(async () => {
    for (const r of list.filter((x) => x.do === 'match')) {
      await fixMatch(r.item_id, r.match!.tmdb_id);
      mark([r], 'used');
    }
    const fixes = list.filter((x) => x.do === 'fix');
    if (fixes.length) {
      const got = await fixFindingsBatched(scanId, fixes.flatMap((r) => r.findings));
      const none = (r: Row) => r.finding_ids.some((id) => got.no_better?.includes(id));
      mark(fixes.filter((r) => !none(r)), 'fixing');
      mark(fixes.filter(none), 'no_better');
      const failed = got.submitted.find((s) => s.error);
      if (failed) setErr(failed.error!);
    }
    const hide = list.filter((x) => x.do === 'ignore');
    const ids = hide.flatMap((r) => r.finding_ids);
    for (let i = 0; i < ids.length; i += 500) await ignoreFindings(scanId, ids.slice(i, i + 500));
    mark(hide, 'hidden');
    if (fixes.length || hide.length) onChanged();
  });

  const saved = rows.filter((r) => r.state === 'used');
  const applySaved = () => work(async () => {
    for (let i = 0; i < saved.length; i += 50) {
      const part = saved.slice(i, i + 50);
      await bulkRun('apply', part.map((r) => r.item_id));
      mark(part, 'applying');
    }
  });

  if (on === null) return null;
  if (!on) {
    return (
      <p className="muted">
        The assistant can go through these findings and suggest what to do. <a href="#/assistant">Turn on match suggestions</a>
      </p>
    );
  }
  const chosen = rows.filter((r) => r.on && !r.state);
  return (
    <section className="health-group" aria-label="Assistant review">
      <div className="run-controls">
        {progress
          ? <button className="btn" onClick={() => { stop.current = true; }}>Stop</button>
          : <button className="btn" disabled={busy} onClick={() => void run()}>{rows.length ? 'Continue' : 'Let the assistant look'}</button>}
        {rows.length > 0 && (
          <button className="btn primary" disabled={busy || !chosen.length} onClick={() => void approve(chosen)}>
            Approve {chosen.length} selected
          </button>
        )}
        {saved.length > 0 && (
          <button className="btn" disabled={busy || dryRun}
                  title={dryRun ? 'dry_run is true — set it false in config to write files' : undefined}
                  onClick={() => void applySaved()}>Apply {saved.length} new match{saved.length === 1 ? '' : 'es'}</button>
        )}
        <span className="muted" role="status">
          {progress ?? summary ?? 'It judges the findings that have no plain fix, or only the ones you have selected. Nothing changes before you approve.'}
        </span>
      </div>
      {err && <div className="field-msg err">{err}</div>}
      {GROUPS.map(([kind, title, note]) => {
        const mine = rows.filter((r) => r.do === kind);
        if (!mine.length) return null;
        const open = mine.filter((r) => !r.state && !(kind === 'fix' && dryRun));
        const allOn = open.length > 0 && open.every((r) => r.on);
        return (
          <div key={kind}>
            <h4 style={{ margin: '14px 0 0' }}>
              {title} <span className="muted" style={{ fontWeight: 400 }}>{mine.length} · {note}</span>
              {kind !== 'advice' && open.length > 1 && (
                <button className="btn btn-ghost" style={{ marginLeft: 8 }}
                        onClick={() => setRows((rs) => rs.map((r) => (open.includes(r) ? { ...r, on: !allOn } : r)))}>
                  {allOn ? 'Select none' : 'Select all'}
                </button>
              )}
            </h4>
            <ul className="fix-match-list" style={{ maxHeight: 'none' }}>
              {mine.map((r) => (
                <li key={r.key}>
                  {kind !== 'advice' && !r.state && (
                    <input type="checkbox" checked={r.on} disabled={busy || (kind === 'fix' && dryRun)}
                           aria-label={`${title}: ${r.item_name}`}
                           onChange={() => setRows((rs) => rs.map((x) => (x.key === r.key ? { ...x, on: !x.on } : x)))} />
                  )}
                  {r.match && (r.match.poster
                    ? <img src={proxyUrl('poster', r.match.poster)} alt="" loading="lazy" /> : <span className="fix-match-none" />)}
                  <div>
                    {onOpen && r.findings[0]
                      ? <button className="link" onClick={() => onOpen(r.item_id, r.item_name, r.findings[0].library)}>{r.item_name}</button>
                      : <strong>{r.item_name}</strong>}
                    {r.match && <> is probably <strong>{r.match.title}</strong>{' '}
                      <span className="muted">{r.match.year || 'no year'} · TMDb {r.match.tmdb_id}</span></>}
                    <p style={{ display: 'block' }}>{r.why}{!r.sure && <span className="muted"> (not sure)</span>}</p>
                    {[...new Set(r.findings.map(describe))].map((text) => (
                      <p key={text} className="muted" style={{ display: 'block' }}>Finding: {text}</p>
                    ))}
                  </div>
                  {r.state && <span className="muted">{DONE[r.state]}</span>}
                </li>
              ))}
            </ul>
          </div>
        );
      })}
    </section>
  );
}
