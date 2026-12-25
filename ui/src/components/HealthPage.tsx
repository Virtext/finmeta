import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  clearIgnores, deleteScan, fixFindingsBatched, getConfig, getFindings, getHelp, getLatestScan,
  ignoreFindings, pollJob, startScan, TERMINAL_STATUSES,
} from '../api';
import type {
  FindingsResp, HelpResp, JobResp, LatestScanResp, LibraryView, ScanFinding, Severity,
} from '../types';
import HealthReview from './HealthReview';
import HelpIcon from './HelpIcon';
import DuplicateCompareView from './DuplicateCompare';
import DuplicateTrash from './DuplicateTrash';
import StatsPanel from './StatsPanel';
import { srv, useServerInfo } from '../serverCaps';

interface Props {
  libraries: LibraryView[];
  dryRun: boolean;
  onBack: () => void;
  /** Open an item on the main page (item scope) -- despite the name, used
   * for any finding row's item name, not just the candidate_picker button. */
  onPickArtwork?: (itemId: string, itemName: string, library: string) => void;
  /** Modern shell: one page per check group (/health/<group>). Set -> only that
   *  group, loaded in pages of 500; the group cards then navigate via onGroup. */
  group?: string;
  onGroup?: (group: string | null) => void;
}

const PAGE_SIZE = 100;

// One card per check group, in the order a user cares about them.
export const GROUP_LABELS: Record<string, string> = {
  artwork: 'Artwork',
  artwork_quality: 'Artwork quality',
  metadata: 'Metadata',
  media: 'Resolution / HDR',
  duplicates: 'Duplicates',
  episodes: 'Missing episodes',
  path_unmapped: 'Path mappings',
};
export const GROUP_ORDER = Object.keys(GROUP_LABELS);

const SEVERITY_LABELS: Record<Severity, string> = {
  error: 'Errors',
  warning: 'Warnings',
  info: 'Info',
};

const CHECK_LABELS: Record<string, string> = {
  'artwork.missing': 'Missing artwork',
  'artwork.stale_jellyfin': 'Jellyfin has not picked up the file',
  'artwork.orphan_jellyfin': 'Image in Jellyfin, no file on disk',
  'artwork_quality.low_resolution': 'Low-resolution artwork',
  'artwork_quality.tiny_file': 'Suspiciously small artwork file',
  'artwork_quality.unreadable': 'Unreadable artwork file',
  'media.no_stream': 'No video stream',
  'media.missing_resolution': 'No resolution reported',
  'media.missing_hdr': 'No HDR information on a 4K item',
  'media.format_mismatch': 'Filename and stream disagree',
  'media.low_resolution': 'Below the resolution floor',
  'metadata.no_provider_id': 'Not identified',
  'metadata.missing_overview': 'No description',
  'metadata.missing_year': 'No year',
  'metadata.missing_fields': 'Thin metadata',
  'metadata.tmdb_unmatched': 'TMDb has no match',
  'metadata.year_mismatch': 'Probably the wrong title',
  'metadata.locked_by_finmeta': 'Locked by Finmeta (episodes not updating)',
  'episodes.missing_season': 'Season missing entirely',
  'episodes.missing_episodes': 'Missing episodes',
  'episodes.not_in_sonarr': 'Not managed by Sonarr',
  'duplicates.same_provider_id': 'Same title twice',
  'duplicates.same_folder': 'Two movies in one folder',
  'duplicates.multi_version': 'Multiple versions in one item',
  path_unmapped: 'No path mapping',
};

/** Human label for a check code, falling back to the code itself. */
export function checkLabel(code: string): string {
  if (CHECK_LABELS[code]) return CHECK_LABELS[code];
  const parts = code.split('.');
  // "artwork.missing.poster" -> "Missing artwork (poster)"
  const head = parts.slice(0, 2).join('.');
  if (CHECK_LABELS[head]) {
    return parts.length > 2 ? `${CHECK_LABELS[head]} (${parts[2]})` : CHECK_LABELS[head];
  }
  return code;
}

/** What this finding actually says, in a sentence, from its detail payload. */
function describe(f: ScanFinding): string {
  const d = f.detail || {};
  // Scanner sets this on artwork findings for unidentified items (no fix here).
  if (f.fix_kind === 'external' && f.check_code.startsWith('artwork') && d.note) return String(d.note);
  // Scanner: TMDb itself has none of the missing fields, so no apply can fill them.
  if (f.fix_kind === 'external' && d.no_source && d.note) return String(d.note);
  if (f.check_code.startsWith('artwork.missing.')) {
    return `No ${d.kind} on disk or in Jellyfin — Finmeta can download and write it.`;
  }
  if (f.check_code.startsWith('artwork.stale_jellyfin.')) {
    return `The ${d.kind} file exists but Jellyfin shows no ${d.kind}. It needs to re-read the folder.`;
  }
  if (f.check_code.startsWith('artwork.orphan_jellyfin.')) {
    return `Jellyfin has a ${d.kind}, but there is no ${d.kind} file Finmeta owns (so it cannot overlay it).`;
  }
  if (f.check_code === 'metadata.no_provider_id') {
    return 'No TMDb/IMDb/TVDb id, so Finmeta cannot look this item up at all — no artwork, no metadata, no overlays. Use Fix match, or identify it in Jellyfin.';
  }
  if (f.check_code === 'metadata.missing_overview') {
    return d.writes_nfo
      ? 'No description. Finmeta writes one into the NFO on apply (Jellyfin must be set to read NFO files).'
      : 'No description. This library does not write NFOs, so fix it in Jellyfin.';
  }
  if (f.check_code === 'metadata.missing_year') {
    return 'No production year, which also means the year cannot be checked against TMDb.';
  }
  if (f.check_code === 'metadata.missing_fields') {
    return `Empty: ${(d.fields || []).join(', ')}.`;
  }
  if (f.check_code === 'metadata.tmdb_unmatched') {
    return `TMDb has no match — ${d.reason || 'no reason recorded'}. Use Fix match, or identify it in Jellyfin; Finmeta never guesses.`;
  }
  if (f.check_code === 'metadata.locked_by_finmeta') {
    return d.note || 'Locked in Jellyfin by an older Finmeta tvshow.nfo.';
  }
  if (f.check_code === 'metadata.year_mismatch') {
    return `Jellyfin says ${d.jellyfin_year}, TMDb ${d.tmdb_id} says ${d.tmdb_year} (matched by ${d.matched_by}). A year this far out almost always means the wrong title.`;
  }
  if (f.check_code === 'episodes.missing_season') {
    return `Nothing from season ${d.season} is on disk — ${d.count} aired, monitored episode(s) missing.`;
  }
  if (f.check_code === 'episodes.missing_episodes') {
    return `Season ${d.season}: ${d.count} aired, monitored episode(s) have no file.`;
  }
  if (f.check_code === 'episodes.not_in_sonarr') {
    return 'No Sonarr series matches this show, so Finmeta cannot tell what is missing. Deliberately unmanaged shows are fine to ignore.';
  }
  if (f.check_code === 'duplicates.same_provider_id') {
    return `${d.count} items share ${d.provider} id ${d.provider_id}.`;
  }
  if (f.check_code === 'duplicates.same_folder') {
    return `${d.count} movies resolve to the same folder — they would fight over the same poster.jpg.`;
  }
  if (f.check_code === 'duplicates.multi_version') {
    return `${d.versions} versions in one item. ${d.note || ''}`.trim();
  }
  if (f.check_code.startsWith('artwork_quality.low_resolution.')) {
    return `${d.kind} is ${d.width}×${d.height}, below the ${d.floor}px floor. ${d.note || ''}`.trim();
  }
  if (f.check_code.startsWith('artwork_quality.tiny_file.')) {
    return `The ${d.kind} file is only ${Math.round((d.bytes || 0) / 1024)} kB (floor ${Math.round((d.floor_bytes || 0) / 1024)} kB) — almost certainly a placeholder or a truncated download.`;
  }
  if (f.check_code.startsWith('artwork_quality.unreadable.')) {
    return `No image library can open this ${d.kind} file, so neither Jellyfin nor the overlay renderer can use it.`;
  }
  if (f.check_code === 'media.no_stream') {
    return 'Jellyfin reports no video stream — it has never probed this file, or the file is unreadable.';
  }
  if (f.check_code === 'media.missing_resolution') {
    return 'The video stream has no height, so the resolution badge has nothing to show.';
  }
  if (f.check_code === 'media.missing_hdr') {
    return `4K (${d.height}px) with no dynamic-range information at all — not even SDR — so the HDR badge silently disappears.`;
  }
  if (f.check_code === 'media.format_mismatch') {
    const what = d.aspect === 'resolution' ? 'resolution' : 'dynamic range';
    return `The filename claims ${d.claimed} (${what}) but the stream reports ${d.detected}.`;
  }
  if (f.check_code === 'media.low_resolution') {
    return `Video is ${d.height}px tall, below the ${d.floor}px floor you configured.`;
  }
  if (f.check_code === 'path_unmapped') {
    return `${d.count} item(s) under ${d.prefix} have no path mapping, so every disk check is blind for them.`;
  }
  return JSON.stringify(d);
}

/** Extra rows worth showing under the sentence (paths, members, samples). */
function detailLines(f: ScanFinding): string[] {
  const d = f.detail || {};
  if (Array.isArray(d.missing)) {
    const lines = [d.missing.join(', ')];
    if (d.missing_truncated) lines.push(`…and ${d.missing_truncated} more`);
    return lines;
  }
  if (Array.isArray(d.members)) {
    const lines = d.members.map((m: any) => `${m.name} — ${m.path || '(no path)'}`);
    if (d.members_truncated) lines.push(`…and ${d.members_truncated} more`);
    return lines;
  }
  if (Array.isArray(d.samples)) return d.samples;
  if (typeof d.file === 'string') return [d.file];
  if (typeof d.path === 'string' && d.path) return [d.path];
  return [];
}

const FIX_LABELS: Record<string, string> = {
  apply_item: 'Fix (apply)',
  refresh_item: 'Refresh in Jellyfin',
  // 2026-11-10: "try to upgrade low quality artwork" -- best-effort
  // reshuffle+apply via the same endpoint, alongside the still-offered
  // manual "Pick artwork…" link (onPickArtwork) for when it doesn't help.
  candidate_picker: 'Try to upgrade',
  unlock_refresh: 'Unlock & refresh in Jellyfin',
  external: '',
  none: '',
};

async function allOfCheck(scanId: string, code: string | null, severity: Severity | null, library: string | null) {
  const all: ScanFinding[] = [];
  for (let off = 0; ; off += 500) {
    const r = await getFindings(scanId, {
      check: code || undefined, severity: severity || undefined, library: library || undefined, limit: 500, offset: off,
    });
    all.push(...r.findings.filter((f) => !code?.includes('.') || f.check_code === code));
    if (!r.has_more) return all;
  }
}

const WRONG_MATCH = ['metadata.no_provider_id', 'metadata.tmdb_unmatched', 'metadata.year_mismatch'];

export default function HealthPage({ libraries, dryRun, onBack, onPickArtwork, group, onGroup }: Props) {
  const server = useServerInfo().name;
  const [scope, setScope] = useState<string>('');            // '' = all libraries
  const [deep, setDeep] = useState(false);                   // tier 2
  const [latest, setLatest] = useState<LatestScanResp | null>(null);
  const [findings, setFindings] = useState<FindingsResp | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [groupFilter, setGroupFilter] = useState<string | null>(group ?? null);
  useEffect(() => { setGroupFilter(group ?? null); }, [group]);
  const pageSize = group ? 500 : PAGE_SIZE;
  const pickGroup = (g: string | null) => (onGroup ? onGroup(g) : setGroupFilter(g));
  const [severityFilter, setSeverityFilter] = useState<Severity | null>(null);
  const [libFilter, setLibFilter] = useState<string | null>(null);
  const [offset, setOffset] = useState(0);

  const [job, setJob] = useState<JobResp | null>(null);
  const [scanning, setScanning] = useState(false);
  const stopPoll = useRef<(() => void) | null>(null);

  // Keyed by id so a "select all" in a category can hold rows that aren't
  // on the loaded page (fix batching needs each row's item_id).
  const [selected, setSelected] = useState<Map<number, ScanFinding>>(new Map());
  const [busy, setBusy] = useState<string | null>(null);
  const [fixMsg, setFixMsg] = useState<string | null>(null);
  const [fixErr, setFixErr] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [jellyfinUrl, setJellyfinUrl] = useState<string>('');
  const [help, setHelp] = useState<HelpResp | null>(null);
  // Help text lives in the backend registry (SPEC S9 §B), never here.
  const helpFor = useCallback(
    (key: string) => help?.help[key]?.long, [help]);

  useEffect(() => () => stopPoll.current?.(), []);

  useEffect(() => {
    getHelp().then(setHelp).catch(() => { /* help is additive */ });
  }, []);

  useEffect(() => {
    getConfig()
      .then((c) => setJellyfinUrl(String(c.parsed?.server?.url || '').replace(/\/+$/, '')))
      .catch(() => { /* deep links are a nice-to-have */ });
  }, []);

  const loadFindings = useCallback(async (scanId: string, nextOffset = 0, isCurrent: () => boolean = () => true) => {
    const resp = await getFindings(scanId, {
      check: groupFilter || undefined,
      severity: severityFilter || undefined,
      library: libFilter || undefined,
      limit: pageSize,
      offset: nextOffset,
    });
    if (!isCurrent()) return;
    setFindings((prev) => (nextOffset > 0 && prev
      ? { ...resp, findings: [...prev.findings, ...resp.findings] }
      : resp));
    setOffset(nextOffset);
  }, [groupFilter, severityFilter, libFilter, pageSize]);

  // Filters can change faster than a reload returns: only the latest one may set state.
  const reloadSeq = useRef(0);
  const reload = useCallback(async () => {
    const seq = ++reloadSeq.current;
    const isCurrent = () => seq === reloadSeq.current;
    setError(null);
    try {
      const l = await getLatestScan();
      if (!isCurrent()) return;
      setLatest(l);
      if (l.scan) await loadFindings(l.scan.scan_id, 0, isCurrent);
      else setFindings(null);
    } catch (e) {
      if (isCurrent()) setError((e as Error).message);
    } finally {
      if (isCurrent()) setLoading(false);
    }
  }, [loadFindings]);

  useEffect(() => { reload(); }, [reload]);

  const runScan = useCallback(() => {
    setScanning(true); setFixMsg(null); setFixErr(null); setError(null); setJob(null);
    startScan(scope || undefined, deep ? 2 : 1).then((r) => {
      stopPoll.current = pollJob(r.job_id, (jb) => {
        setJob(jb);
        if (TERMINAL_STATUSES.has(jb.status)) {
          setScanning(false);
          setSelected(new Map());
          reload();
        }
      }, (e) => {
        setError(e.message);
        setScanning(false);
      });
    }).catch((e) => { setError((e as Error).message); setScanning(false); });
  }, [scope, deep, reload]);

  const progressLine = useMemo(() => {
    const lines = (job?.log || []).filter((l) => l.message.includes('progress'));
    return lines.length ? lines[lines.length - 1].message : null;
  }, [job]);

  const grouped = useMemo(() => {
    const out = new Map<string, ScanFinding[]>();
    for (const f of findings?.findings || []) {
      const key = f.check_code;
      if (!out.has(key)) out.set(key, []);
      out.get(key)!.push(f);
    }
    return [...out.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  }, [findings]);

  const fixable = useCallback(
    (f: ScanFinding) => f.fix_kind === 'apply_item' || f.fix_kind === 'refresh_item'
      || f.fix_kind === 'candidate_picker' || f.fix_kind === 'unlock_refresh',
    [],
  );

  const toggle = (f: ScanFinding) => setSelected((prev) => {
    const next = new Map(prev);
    if (next.has(f.id)) next.delete(f.id); else next.set(f.id, f);
    return next;
  });

  // Every finding of one check (with the current library/severity filters),
  // not just the loaded page.
  const selectCategory = useCallback(async (code: string, on: boolean) => {
    if (!latest?.scan) return;
    setFixErr(null);
    setBusy(`select:${code}`);
    try {
      const all = await allOfCheck(latest.scan.scan_id, code, severityFilter, libFilter);
      setSelected((prev) => {
        const next = new Map(prev);
        all.forEach((f) => (on ? next.set(f.id, f) : next.delete(f.id)));
        return next;
      });
    } catch (e) {
      setFixErr((e as Error).message);
    } finally {
      setBusy(null);
    }
  }, [latest, severityFilter, libFilter]);

  // "Fix first": every open finding of that check in the whole scan.
  const fixCheck = async (code: string, n: number) => {
    if (!latest?.scan) return;
    if (!window.confirm(`Fix ${n} finding${n === 1 ? '' : 's'}: ${srv(checkLabel(code))}?\n\nThis starts one run per title, one after the other.`)) return;
    setFixErr(null); setBusy('fix');
    try {
      const all = await allOfCheck(latest.scan.scan_id, code, null, null);
      await submitFix(all.filter((f) => fixable(f) && !f.fixed_at));
    } catch (e) {
      setFixErr((e as Error).message); setBusy(null);
    }
  };

  const toggleGroup = (code: string) => setCollapsed((prev) => {
    const next = new Set(prev);
    if (next.has(code)) next.delete(code); else next.add(code);
    return next;
  });

  const submitFix = useCallback(async (targets: ScanFinding[]) => {
    if (!latest?.scan || !targets.length) return;
    setFixMsg(null); setFixErr(null); setBusy('fix');
    try {
      // Batched: the backend refuses more than 50 distinct items in one
      // request, and "fix selected" across a whole library's findings
      // routinely exceeds that (operator hit "153 > 50" on a real
      // deployment, same endpoint this page also calls).
      const r = await fixFindingsBatched(latest.scan.scan_id, targets);
      const started = r.submitted.filter((s) => s.run_id && s.action !== 'unlock_refresh').length;
      const queued = r.submitted.filter((s) => s.queued).length;
      const refreshed = r.submitted.filter((s) => s.action === 'refresh_item' && !s.error).length;
      const unlocked = r.submitted.filter((s) => s.action === 'unlock_refresh' && s.run_id)
        .reduce((n, s) => n + (s.series ?? 0), 0);
      const unlockBusy = r.submitted.find((s) => s.action === 'unlock_refresh' && s.error);
      const failed = r.submitted.filter((s) => s.error).length;
      const parts: string[] = [];
      if (started) parts.push(`${started} apply run started`);
      if (queued) parts.push(`${queued} queued`);
      if (refreshed) parts.push(`${refreshed} ${server} refresh requested`);
      if (unlocked) parts.push(`repair started for ${unlocked} series (progress in Activity)`);
      if (unlockBusy) parts.push(unlockBusy.error!);
      if (failed) parts.push(`${failed} failed`);
      if (r.no_source?.length) parts.push(`${r.no_source.length} have no such image at any source`);
      if (r.no_better?.length) parts.push(`${r.no_better.length} have no larger image at any source (Ignore them, or lower the floor in Settings)`);
      if (r.not_fixable.length) parts.push(`${r.not_fixable.length} not fixable here`);
      setFixMsg(`${parts.join(' · ') || 'Nothing to do'}. Rescan to confirm.`);
      setSelected(new Map());
      const l = await getLatestScan();
      setLatest(l);
      if (l.scan) await loadFindings(l.scan.scan_id, 0);
    } catch (e) {
      setFixErr((e as Error).message);
    } finally {
      setBusy(null);
    }
  }, [latest, loadFindings]);

  const submitIgnore = useCallback(async (targets: ScanFinding[]) => {
    if (!latest?.scan || !targets.length) return;
    setFixMsg(null); setFixErr(null); setBusy('ignore');
    try {
      let n = 0;
      for (let i = 0; i < targets.length; i += 500) {
        n += (await ignoreFindings(latest.scan.scan_id, targets.slice(i, i + 500).map((f) => f.id))).ignored;
      }
      setFixMsg(`${n} finding(s) ignored — later scans won't report them again.`);
      setSelected(new Map());
      const l = await getLatestScan();
      setLatest(l);
      if (l.scan) await loadFindings(l.scan.scan_id, 0);
    } catch (e) {
      setFixErr((e as Error).message);
    } finally {
      setBusy(null);
    }
  }, [latest, loadFindings]);

  const showIgnored = useCallback(async () => {
    if (!window.confirm('Show every ignored finding again from the next scan on?')) return;
    try {
      const r = await clearIgnores();
      setFixMsg(`${r.cleared} ignored finding(s) will be reported again — rescan to see them.`);
      setLatest(await getLatestScan());
    } catch (e) {
      setFixErr((e as Error).message);
    }
  }, []);

  const clearScan = useCallback(async () => {
    if (!latest?.scan) return;
    if (!window.confirm('Delete this scan and its findings?')) return;
    try {
      await deleteScan(latest.scan.scan_id);
      setFindings(null);
      await reload();
    } catch (e) {
      setFixErr((e as Error).message);
    }
  }, [latest, reload]);

  const counts = latest?.counts;
  const health = latest?.health;
  const scan = latest?.scan || null;
  const selectedAll = useMemo(() => [...selected.values()], [selected]);
  const selectedFixable = useMemo(() => selectedAll.filter(fixable), [selectedAll, fixable]);

  return (
    <div className="settings-page">
      <header className="settings-header">
        <button className="btn settings-back" onClick={onBack}>← Back</button>
        <h2>Library health <HelpIcon help={helpFor('feature.page.health')} /></h2>
        {scan && (
          <button className="btn btn-ghost" onClick={clearScan} title="Delete this scan">
            Clear results
          </button>
        )}
      </header>

      <div className="health-bar">
        <label className="health-field">
          <span className="muted">Scope</span>
          <select value={scope} onChange={(e) => setScope(e.target.value)} disabled={scanning}>
            <option value="">All configured libraries</option>
            {libraries.map((l) => (
              <option key={l.name} value={l.name}>{l.name}</option>
            ))}
          </select>
        </label>
        <label
          className="health-field"
          title="Adds the TMDb match checks and Sonarr's missing-episode list. Much slower: one TMDb lookup per item and one Sonarr request per series."
        >
          <input
            type="checkbox" checked={deep} disabled={scanning}
            onChange={(e) => setDeep(e.target.checked)}
          />
          <span className="muted">Deep scan (TMDb / Sonarr)</span>
        </label>
        <button className="btn primary" onClick={runScan} disabled={scanning}>
          {scanning ? 'Scanning…' : 'Scan now'}
        </button>
        <span className="muted health-note">
          A scan is read-only and works under DRY RUN, but it holds the single run slot
          while it works — applies wait for it.
        </span>
      </div>

      {scanning && (
        <div className="health-progress">
          <span className="spinner-dot" /> {progressLine || 'Starting…'}
        </div>
      )}
      {error && <div className="field-msg err health-msg">{error}</div>}

      <div className="settings-body">
        {loading && <p className="muted">Loading…</p>}

        {!loading && !scan && (
          <div className="health-empty">
            <h3>No scan yet</h3>
            <p className="muted">
              A scan walks the configured libraries and reports what is missing or wrong:
              artwork Finmeta can write, posters {server} has not picked up, duplicate
              titles, and libraries with no path mapping. Nothing is written until you
              click a fix.
            </p>
          </div>
        )}

        {scan && (
          <>
            {!group && health && (
              <div className="health-score">
                <div>
                  <span className="health-score-n">{health.score}</span><span className="muted"> / 100</span>
                  <HelpIcon help={helpFor('feature.scan.score')} />
                  {health.previous !== null && (
                    <div className="muted">
                      {health.score === health.previous ? 'Same as the last scan'
                        : `${health.score > health.previous ? 'Up' : 'Down'} from ${health.previous} in the last scan`}
                    </div>
                  )}
                </div>
                {health.first.length > 0 && (
                  <div className="health-first">
                    <strong>Fix this first</strong>
                    <ol>
                      {health.first.map((x) => (
                        <li key={x.check}>
                          <button className="link" onClick={() => pickGroup(x.check.split('.')[0])}>
                            {srv(checkLabel(x.check))}
                          </button>
                          <span className="muted">
                            {' '}{x.count} title{x.count === 1 ? '' : 's'}{x.points > 0 && `, costs ${x.points} points`}
                          </span>
                          {x.fixable > 0 && (
                            <button className="btn" disabled={busy !== null || (dryRun && !x.check.startsWith('artwork.stale') && x.check !== 'metadata.locked_by_finmeta')}
                                    title={dryRun ? 'dry_run is true — set it false in config to write files' : undefined}
                                    onClick={() => void fixCheck(x.check, x.fixable)}>
                              Fix {x.fixable}
                            </button>
                          )}
                        </li>
                      ))}
                    </ol>
                  </div>
                )}
              </div>
            )}
            <div className="health-summary">
              <div className="health-scan-meta">
                {!!latest?.ignored && (
                  <span className="muted">
                    {latest.ignored} ignored ·{' '}
                    <button className="link" onClick={showIgnored}>show again</button> ·{' '}
                  </span>
                )}
                <strong>{scan.finding_count}</strong> finding(s) in{' '}
                <strong>{scan.items_scanned}</strong> item(s) ·{' '}
                {scan.library || 'all libraries'} ·{' '}
                {scan.tier >= 2 ? 'deep scan' : 'quick scan'} ·{' '}
                {scan.status === 'running' ? 'running…' : scan.status} ·{' '}
                {new Date(scan.started_at).toLocaleString()}
                {scan.status === 'error' && (
                  <span className="field-msg err"> partial results — see the run log</span>
                )}
              </div>
              <div className="health-chips">
                {(['error', 'warning', 'info'] as Severity[]).map((s) => (
                  <button
                    key={s}
                    className={`health-chip sev-${s} ${severityFilter === s ? 'active' : ''}`}
                    onClick={() => { setSeverityFilter(severityFilter === s ? null : s); }}
                  >
                    {SEVERITY_LABELS[s]} <strong>{counts?.by_severity?.[s] || 0}</strong>
                  </button>
                ))}
                {libraries.length > 1 && (
                  <select
                    className="health-lib-filter"
                    value={libFilter || ''}
                    onChange={(e) => setLibFilter(e.target.value || null)}
                  >
                    <option value="">Every library</option>
                    {libraries.map((l) => <option key={l.name} value={l.name}>{l.name}</option>)}
                  </select>
                )}
              </div>
              <div className="health-cards">
                {GROUP_ORDER.filter((g) => (counts?.by_group?.[g] || 0) > 0).map((g) => (
                  <button
                    key={g}
                    className={`health-card ${groupFilter === g ? 'active' : ''}`}
                    onClick={() => pickGroup(groupFilter === g ? null : g)}
                  >
                    <span className="health-card-n">{counts?.by_group?.[g]}</span>
                    <span className="health-card-label">{GROUP_LABELS[g]}</span>
                  </button>
                ))}
                {!scan.finding_count && (
                  <div className="health-clean">Nothing to fix 🎉</div>
                )}
              </div>
            </div>

            <StatsPanel scanId={scan.scan_id} scanStatus={scan.status} />

            {group && <h2 className="health-group-title">{GROUP_LABELS[group] ?? group}</h2>}
            {((groupFilter && !group) || severityFilter || libFilter) && (
              <div className="health-filters muted">
                Filtered: {[!group && groupFilter && GROUP_LABELS[groupFilter], severityFilter,
                  libFilter].filter(Boolean).join(' · ')}
                <button
                  className="btn btn-ghost"
                  onClick={() => { setGroupFilter(group ?? null); setSeverityFilter(null); setLibFilter(null); }}
                >
                  Clear filters
                </button>
              </div>
            )}

            {(selectedAll.length > 0 || fixMsg || fixErr || busy) && (
              <div className="health-bulk">
                {selectedAll.length > 0 && (
                  <>
                    <span>{selectedAll.length} selected</span>
                    <button
                      className="btn primary"
                      disabled={busy !== null || selectedFixable.length === 0}
                      title={selectedFixable.length === 0 ? 'None of the selected findings has an automatic fix' : undefined}
                      onClick={() => submitFix(selectedFixable)}
                    >
                      {busy === 'fix' ? 'Fixing…' : `Fix ${selectedFixable.length}`}
                    </button>
                    <button className="btn" disabled={busy !== null} onClick={() => submitIgnore(selectedAll)}>
                      {busy === 'ignore' ? 'Ignoring…' : `Ignore ${selectedAll.length}`}
                    </button>
                    <button className="btn btn-ghost" disabled={busy !== null} onClick={() => setSelected(new Map())}>
                      Deselect
                    </button>
                  </>
                )}
                {busy?.startsWith('select:') && <span className="muted">Selecting…</span>}
                {fixMsg && <div className="field-msg ok health-msg">{fixMsg}</div>}
                {fixErr && <div className="field-msg err health-msg">{fixErr}</div>}
              </div>
            )}

            {(!group || group === "duplicates") && <DuplicateTrash />}
            {scan.status !== 'running' && scan.finding_count > 0 && (
              <HealthReview key={scan.scan_id} scanId={scan.scan_id} dryRun={dryRun}
                load={async () => (selectedAll.length ? selectedAll
                  : allOfCheck(scan.scan_id, groupFilter, severityFilter, libFilter))}
                describe={(f) => srv(describe(f))} onOpen={onPickArtwork} onChanged={() => void reload()} />
            )}
            {grouped.map(([code, rows]) => (
              <section className="health-group" key={code}>
                <h3 onClick={() => toggleGroup(code)}>
                  <span className="health-group-caret">
                    {collapsed.has(code) ? '▸' : '▾'}
                  </span>
                  {srv(checkLabel(code))}
                  <HelpIcon help={helpFor(`feature.scan.${rows[0].group}`)} />
                  <span className="muted health-group-count">{rows.length}</span>
                  <span className={`health-sev sev-${rows[0].severity}`}>
                    {rows[0].severity}
                  </span>
                  {(() => {
                    const n = (severityFilter || libFilter) ? null : counts?.by_check?.[code];
                    const allOn = rows.every((f) => selected.has(f.id));
                    return (
                      <button
                        className="btn btn-ghost health-group-select"
                        disabled={busy !== null}
                        onClick={(e) => { e.stopPropagation(); void selectCategory(code, !allOn); }}
                      >
                        {allOn ? 'Deselect all' : `Select all${n ? ` ${n}` : ''}`}
                      </button>
                    );
                  })()}
                </h3>
                {!collapsed.has(code) && (
                  <ul className="health-rows">
                    {rows.map((f) => (
                      <li className="health-row" key={f.id}>
                        <input
                          type="checkbox"
                          checked={selected.has(f.id)}
                          onChange={() => toggle(f)}
                          aria-label={`Select ${f.item_name}`}
                        />
                        <div className="health-row-main">
                          <div className="health-row-head">
                            {/* Clickable regardless of fix_kind (operator-
                                requested 2026-11-10): even a finding with
                                no automatic fix should let you open the
                                real item and look/fix it by hand. Reuses
                                the SAME onPickArtwork callback the
                                candidate_picker button below already
                                calls -- it was never actually specific to
                                that fix kind. */}
                            {f.item_id && onPickArtwork ? (
                              <button
                                className="link"
                                style={{ fontWeight: 600, fontSize: 'inherit' }}
                                onClick={() => onPickArtwork(f.item_id!, f.item_name, f.library)}
                              >
                                {f.item_name || f.library}
                              </button>
                            ) : (
                              <strong>{f.item_name || f.library}</strong>
                            )}
                            <span className="muted">{f.library}</span>
                            {f.fixed_at && (
                              <span className="badge skipped">fix submitted — rescan to confirm</span>
                            )}
                          </div>
                          <div className="health-row-desc">{srv(describe(f))}</div>
                          {detailLines(f).map((line, i) => (
                            <div className="health-row-path muted" key={i}>{line}</div>
                          ))}
                          {f.check_code.startsWith('duplicates.') && f.media_type === 'movie' && (
                            <DuplicateCompareView itemIds={
                              Array.isArray(f.detail?.members)
                                ? (f.detail.members as { item_id: string }[]).map((m) => m.item_id)
                                : f.item_id ? [f.item_id] : []} />
                          )}
                        </div>
                        <div className="health-row-actions">
                          {fixable(f) && (
                            <button
                              className="btn"
                              disabled={(f.fix_kind === 'apply_item' || f.fix_kind === 'candidate_picker') && dryRun}
                              title={(f.fix_kind === 'apply_item' || f.fix_kind === 'candidate_picker') && dryRun
                                ? 'dry_run is true — set it false in config to write files'
                                : undefined}
                              onClick={() => submitFix([f])}
                            >
                              {srv(FIX_LABELS[f.fix_kind] ?? '')}
                            </button>
                          )}
                          {f.fix_kind === 'candidate_picker' && f.item_id && onPickArtwork && (
                            <button
                              className="btn"
                              onClick={() => onPickArtwork(f.item_id!, f.item_name, f.library)}
                            >
                              {/* Opens the manual picker; the button above is the
                                  automatic attempt and owns the "Try to upgrade" label. */}
                              Pick artwork…
                            </button>
                          )}
                          {WRONG_MATCH.includes(f.check_code) && f.item_id && onPickArtwork && (
                            <button className="btn" onClick={() => onPickArtwork(f.item_id!, f.item_name, f.library)}>
                              Fix match…
                            </button>
                          )}
                          {f.fix_kind === 'external' && f.detail?.sonarr && (
                            <a className="btn" href={String(f.detail.sonarr)}
                               target="_blank" rel="noreferrer">
                              Open in Sonarr
                            </a>
                          )}
                          {f.fix_kind === 'external' && !f.detail?.sonarr
                            && f.item_id && jellyfinUrl && server === 'Jellyfin' && (
                            <a
                              className="btn"
                              href={`${jellyfinUrl}/web/#/details?id=${encodeURIComponent(f.item_id)}`}
                              target="_blank"
                              rel="noreferrer"
                            >
                              Open in Jellyfin
                            </a>
                          )}
                          {f.fix_kind === 'none' && (
                            <span className="muted health-nofix">report only</span>
                          )}
                          <button
                            className="btn btn-ghost"
                            disabled={busy !== null}
                            title="Hide this finding now and in later scans"
                            onClick={() => submitIgnore([f])}
                          >
                            Ignore
                          </button>
                          {f.check_code === 'path_unmapped' && (
                            <span className="muted health-nofix">fix in Settings</span>
                          )}
                        </div>
                      </li>
                    ))}
                  </ul>
                )}
              </section>
            ))}

            {findings?.has_more && (
              <button
                className="btn load-more-btn"
                onClick={() => scan && loadFindings(scan.scan_id, offset + pageSize)}
              >
                Load more ({findings.findings.length} of {findings.total})
              </button>
            )}
          </>
        )}
      </div>
    </div>
  );
}
