import React, { useCallback, useEffect, useState } from 'react';
import {
  Badge, Button, Card, EmptyState, ErrorState, PageHeader, Skeleton, useToast,
} from '../ui';
import type { BadgeTone } from '../ui';
import { fixFindingsBatched, getFindings, getLatestScan, startScan } from '../api';
import type { ScanFinding } from '../types';
import { navigate } from './router';
import { srv, useServerInfo } from '../serverCaps';

// SPEC_S14_UI.md phase P4: "Artwork page" does NOT re-build candidate
// compare/lock/apply -- shell/LibraryPage.tsx's item route already has all
// of that, reusing the real, pre-existing CandidatePicker/PreviewPane.
// What's actually missing, and what this page is, is a CROSS-LIBRARY
// triage list: which items have broken artwork right now (from the S10
// scan's "artwork" + "artwork_quality" groups), with a real one-click fix
// for the two kinds the scanner already knows how to fix automatically
// (apply_item, refresh_item -- via the SAME POST /api/scans/{id}/fix
// HealthPage.tsx already uses), and a "Pick artwork…" link into the real
// per-item view for the kind that genuinely needs a human choice
// (candidate_picker, e.g. low_resolution).

function describe(f: ScanFinding): string {
  const d = f.detail || {};
  if (f.check_code.startsWith('artwork.missing.')) return `No ${d.kind} on disk or in Jellyfin.`;
  if (f.check_code.startsWith('artwork.stale_jellyfin.')) return `${d.kind} file exists, but Jellyfin hasn't picked it up.`;
  if (f.check_code.startsWith('artwork.orphan_jellyfin.')) return `Jellyfin has a ${d.kind}; Finmeta owns no file for it.`;
  if (f.check_code.startsWith('artwork_quality.tiny_file.')) return `${d.kind} file is suspiciously small — likely truncated.`;
  if (f.check_code.startsWith('artwork_quality.unreadable.')) return `${d.kind} file can't be opened as an image.`;
  if (f.check_code.startsWith('artwork_quality.low_resolution.')) return `${d.kind} is only ${d.width}×${d.height}px (floor: ${d.floor}px wide).`;
  return f.check_code;
}

function severityTone(s: string): BadgeTone {
  if (s === 'error') return 'danger';
  if (s === 'warning') return 'warn';
  return 'neutral';
}

const FIX_LABELS: Record<string, string> = {
  apply_item: 'Fix (apply)',
  refresh_item: 'Refresh in Jellyfin',
  // Best-effort, not guaranteed -- ranking already preferred this
  // candidate over every other source, so there may be nothing better.
  candidate_picker: 'Try to upgrade',
};

// One row per title (operator-requested 2026-12-12): a poster and a backdrop
// finding on the same item used to be two rows with two identical buttons.
// Keeps the incoming (severity-sorted) order of each title's first finding.
function groupByItem(findings: ScanFinding[]): ScanFinding[][] {
  const groups = new Map<string, ScanFinding[]>();
  for (const f of findings) {
    const key = f.item_id ? `${f.library}\u0000${f.item_id}` : `#${f.id}`;
    groups.set(key, [...(groups.get(key) ?? []), f]);
  }
  return [...groups.values()];
}

export function ArtworkPage({ dryRun }: { dryRun: boolean }): React.ReactElement {
  const server = useServerInfo().name;
  const { push } = useToast();
  const [scanId, setScanId] = useState<string | null | undefined>(undefined); // undefined = loading
  const [findings, setFindings] = useState<ScanFinding[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [scanning, setScanning] = useState(false);
  const [fixingAll, setFixingAll] = useState(false);

  const load = useCallback(() => {
    setError(null);
    getLatestScan()
      .then((latest) => {
        setScanId(latest.scan?.scan_id ?? null);
        if (!latest.scan) { setFindings([]); return; }
        return Promise.all([
          getFindings(latest.scan!.scan_id, { check: 'artwork', limit: 200 }),
          getFindings(latest.scan!.scan_id, { check: 'artwork_quality', limit: 200 }),
        ]).then(([a, b]) => {
          const all = [...a.findings, ...b.findings];
          all.sort((x, y) => (x.severity === y.severity ? x.item_name.localeCompare(y.item_name)
            : x.severity === 'error' ? -1 : y.severity === 'error' ? 1
            : x.severity === 'warning' ? -1 : 1));
          setFindings(all);
        });
      })
      .catch((e: any) => setError(e?.message ?? 'Could not load artwork findings.'));
  }, []);

  useEffect(() => { load(); }, [load]);

  const runScan = () => {
    setScanning(true);
    startScan(undefined, 1)
      .then(() => { push({ message: 'Scan started — check Activity for progress.' }); })
      .catch((e: any) => push({ message: e?.message ?? 'Could not start the scan.', tone: 'danger' }))
      .finally(() => setScanning(false));
  };

  const fixable = (f: ScanFinding) => f.fix_kind === 'apply_item' || f.fix_kind === 'refresh_item'
    || f.fix_kind === 'candidate_picker';

  const submitFix = (targets: ScanFinding[]) => {
    const ids = targets.map((f) => f.id);
    if (!scanId || ids.length === 0) return;
    // Batched (not a single fixFindings call): the backend refuses more
    // than 50 distinct items in one request, and a real deployment's
    // "fix all" routinely has hundreds (operator hit "153 > 50").
    fixFindingsBatched(scanId, targets)
      .then((r) => {
        // queued ones count too: only the first item gets a run_id straight away
        const started = r.submitted.filter((s) => s.run_id || s.queued).length;
        const refreshed = r.submitted.filter((s) => s.action === 'refresh_item' && !s.error).length;
        const failed = r.submitted.filter((s) => s.error).length;
        const parts = [];
        if (started) parts.push(`${started} item${started === 1 ? '' : 's'} being re-applied`);
        if (r.no_better?.length) parts.push(`${r.no_better.length} have no larger image at any source — not reported again`);
        if (r.no_source?.length) parts.push(`${r.no_source.length} have no such image at any source`);
        if (refreshed) parts.push(`${refreshed} ${server} refresh requested`);
        if (failed) parts.push(`${failed} failed`);
        push({ message: `${parts.join(' · ') || 'Nothing to do'}. Rescan to confirm.` });
        // The backend stamps fixed_at on every submitted finding regardless
        // of run_id/queued (routes_scans.py's fix_findings), so the row is
        // genuinely done with here -- drop it from view instead of leaving
        // it sitting unchanged with only a 5s toast as evidence anything
        // happened (operator-reported: "nothing visible happens" on click).
        const failedIds = new Set(r.submitted.filter((s) => s.error).map((s) => s.item_id));
        setFindings((prev) => prev && prev.filter((f) => !ids.includes(f.id) || failedIds.has(f.item_id ?? '')));
      })
      .catch((e: any) => push({ message: e?.message ?? 'Could not submit the fix.', tone: 'danger' }))
      .finally(() => setFixingAll(false));
  };

  if (error) return <ErrorState title="Could not load artwork findings" description={error} action={<Button onClick={load}>Retry</Button>} />;

  const loading = scanId === undefined || findings === null;
  const fixableFindings = (findings ?? []).filter(fixable);

  return (
    <div>
      <PageHeader
        title="Artwork"
        description={loading ? undefined : `${(findings ?? []).length} finding${(findings ?? []).length === 1 ? '' : 's'} across all libraries`}
        actions={<Button variant="primary" loading={scanning} onClick={runScan}>Rescan</Button>}
      />

      {loading ? (
        <Skeleton height={200} />
      ) : scanId === null ? (
        <EmptyState icon="search" title="No scan yet" description="Run one to see artwork problems here." action={<Button onClick={runScan} loading={scanning}>Scan now</Button>} />
      ) : findings!.length === 0 ? (
        <EmptyState icon="artwork" title="No artwork problems found" description={`Every title has a poster, backdrop and logo ${server} can see.`} />
      ) : (
        <>
          <div style={{ display: 'flex', gap: 10, alignItems: 'center', marginBottom: 14 }}>
            <Button
              size="sm"
              disabled={fixableFindings.length === 0 || dryRun}
              loading={fixingAll}
              onClick={() => { setFixingAll(true); submitFix(fixableFindings); }}
            >
              Fix/try {fixableFindings.length} automatically
            </Button>
            {dryRun && <span style={{ fontSize: 'var(--text-xs)', color: 'var(--text-faint)' }}>dry_run is on — fixes are refused until it's off</span>}
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: 1 }}>
            {groupByItem(findings!).map((group) => {
              const f = group[0];
              const fixes = group.filter(fixable);
              const kinds = [...new Set(fixes.map((x) => x.fix_kind))];
              const worst = group.find((x) => x.severity === 'error') ?? group.find((x) => x.severity === 'warning') ?? f;
              return (
              <Card key={f.id} style={{ borderRadius: 0, borderBottom: '1px solid var(--border-subtle)' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                      {/* Clickable regardless of fix_kind -- even when
                          nothing here can auto-fix it, the operator can
                          still open the real item and look/fix by hand
                          (operator-requested, 2026-11-10). */}
                      {f.item_id ? (
                        <button
                          style={{
                            font: 'inherit', background: 'none', border: 'none', padding: 0, cursor: 'pointer',
                            color: 'var(--accent)', fontWeight: 600, fontSize: 'var(--text-sm)',
                          }}
                          onClick={() => navigate(`/library/${encodeURIComponent(f.library)}/item/${encodeURIComponent(f.item_id!)}`)}
                        >
                          {f.item_name}
                        </button>
                      ) : (
                        <strong style={{ fontSize: 'var(--text-sm)' }}>{f.item_name}</strong>
                      )}
                      <span style={{ fontSize: 'var(--text-xs)', color: 'var(--text-faint)' }}>{f.library}</span>
                      <Badge tone={severityTone(worst.severity)}>{worst.severity}</Badge>
                    </div>
                    {group.map((x) => (
                      <div key={x.id} style={{ fontSize: 'var(--text-sm)', color: 'var(--text-muted)', marginTop: 2 }}>{srv(describe(x))}</div>
                    ))}
                  </div>
                  <div>
                    {fixes.length > 0 && (
                      <Button
                        size="sm"
                        disabled={fixes.some((x) => x.fix_kind === 'apply_item' || x.fix_kind === 'candidate_picker') && dryRun}
                        onClick={() => submitFix(fixes)}
                      >
                        {kinds.length === 1 ? srv(FIX_LABELS[kinds[0]] ?? '') : 'Fix/try all'}
                      </Button>
                    )}
                    {kinds.includes('candidate_picker') && f.item_id && (
                      <Button size="sm" onClick={() => navigate(`/library/${encodeURIComponent(f.library)}/item/${encodeURIComponent(f.item_id!)}`)}>
                        Pick artwork…
                      </Button>
                    )}
                  </div>
                </div>
              </Card>
              );
            })}
          </div>
        </>
      )}
    </div>
  );
}

export default ArtworkPage;
