import type {
  ActivityResp, AuthStatus, BundlesResp, CandidatesResp, FindingsResp, FixResp,
  HelpResp, InspectResp, JobResp, LatestScanResp, LibItemsLightResp,
  LibrariesResp, PlanResp, ProvidersResp, RestoreResp, RunResp, SecretsResp,
  ServiceTestResult, Candidate, SeasonView
} from './types';

// Same-origin API (FastAPI serves both /api/* and the built UI at /).

/** The part of the address that picks the media server: '' for the first one,
 *  '/s/<id>' for the others (backend api/servers.py). Every /api address needs it. */
export const BASE = window.location.pathname.match(/^\/s\/[^/]+/)?.[0] ?? '';

export class ApiError extends Error {
  status: number;
  path: string;
  constructor(status: number, path: string, message: string) {
    super(message);
    this.status = status;
    this.path = path;
  }
  /** Any 401 from the Finmeta API means the session expired — log out. */
  get isUnauthorized(): boolean {
    return this.status === 401;
  }
}

// Any 401 from any page sends the user back to the login screen: ModernApp
// registers this once and flips its own `unauthed` state.
let unauthorizedHandler: (() => void) | null = null;
export function onUnauthorized(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

async function j<T>(path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(BASE + path, init);
  if (!r.ok) {
    let detail = r.statusText;
    try {
      const b = await r.json();
      detail = typeof b.detail === 'string' ? b.detail : JSON.stringify(b);
    } catch {
      /* ignore */
    }
    if (r.status === 401) unauthorizedHandler?.();
    throw new ApiError(r.status, path, `HTTP ${r.status}: ${detail}`);
  }
  return (await r.json()) as T;
}

const enc = (s: string) => encodeURIComponent(s);

export const getLibraries = () => j<LibrariesResp>('/api/libraries');
// 2.5.2: adds the server's new movie/TV libraries to config, switched off.
// Never throws: a server that is not set up yet must not break the page.
export const syncLibraries = () =>
  j<{ added: string[]; error: string | null }>('/api/libraries/sync', { method: 'POST' })
    .catch(() => ({ added: [] as string[], error: null }));
export const getItemsLight = (
  lib: string, opts?: { limit?: number; offset?: number; search?: string; sort?: string; order?: 'asc' | 'desc' },
) => {
  const params = new URLSearchParams();
  if (opts?.limit != null) params.set('limit', String(opts.limit));
  if (opts?.offset != null) params.set('offset', String(opts.offset));
  if (opts?.search) params.set('search', opts.search);
  if (opts?.sort) params.set('sort', opts.sort);
  if (opts?.order) params.set('order', opts.order);
  const qs = params.toString();
  return j<LibItemsLightResp>(`/api/libraries/${enc(lib)}/items/light${qs ? `?${qs}` : ''}`);
};
export const getPlan = (id: string) => j<PlanResp>(`/api/items/${enc(id)}/plan`);
export const getCandidates = (id: string) =>
  j<CandidatesResp>(`/api/items/${enc(id)}/candidates`);

export const getSeasons = (id: string) =>
  j<{ seasons: SeasonView[] }>(`/api/items/${enc(id)}/seasons`);
export const getSeasonCandidates = (id: string, season: number) =>
  j<{ candidates: Candidate[] }>(`/api/items/${enc(id)}/seasons/${season}/candidates`);

export const selectCandidate = (id: string, kind: string, ref: string | null) =>
  j(`/api/items/${enc(id)}/candidates`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ kind, ref }),
  });

// S9d4a step 3: bump per-kind reshuffle counters so the deterministic
// random_top_n preset picks a different candidate on re-plan.
export interface ReshuffleResp { ok: boolean; item_id: string; counts: Record<string, number> }
export const reshuffleItem = (id: string, kinds: string[]) =>
  j<ReshuffleResp>(`/api/items/${enc(id)}/reshuffle`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ kinds }),
  });

// S9d4b: per-row plan handlers — skip a file kind for this item (or unskip).
export interface SkipKindsResp { ok: boolean; item_id: string; kind: string; skipped: string[] }
export const skipItemKind = (id: string, kind: string) =>
  j<SkipKindsResp>(`/api/items/${enc(id)}/skip-kinds`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ kind }),
  });
export const unskipItemKind = (id: string, kind: string) =>
  j<SkipKindsResp>(`/api/items/${enc(id)}/skip-kinds/${enc(kind)}`, { method: 'DELETE' });

// 2.4 metadata field locks (Finmeta-side only; the server's own locks are never touched).
export type FieldValue = string | string[] | null;
export interface FieldLocksResp {
  item_id: string; fields?: string[];
  current?: Record<string, FieldValue>; locked: Record<string, FieldValue>;
}
export const getFieldLocks = (id: string) => j<FieldLocksResp>(`/api/items/${enc(id)}/field-locks`);
/** Without a value: keep what the server shows now. */
export const lockField = (id: string, field: string, value?: FieldValue) =>
  j<FieldLocksResp>(`/api/items/${enc(id)}/field-locks/${enc(field)}`, {
    method: 'PUT',
    ...(value === undefined ? {} : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value }) }),
  });
export const unlockField = (id: string, field: string) =>
  j<FieldLocksResp>(`/api/items/${enc(id)}/field-locks/${enc(field)}`, { method: 'DELETE' });

export const startRun = (action: string, item?: string, library?: string) =>
  j<RunResp>('/api/runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action, item, library }),
  });

export const getJob = (id: string) => j<JobResp>(`/api/jobs/${enc(id)}`);

export const TERMINAL_STATUSES = new Set(['ok', 'partial', 'error', 'refused']);

/** Poll a job until it reaches a terminal status. The next poll starts only
 *  after the previous one resolved. Returns a cancel function. */
export function pollJob(
  runId: string, onTick: (j: JobResp) => void, onError: (e: Error) => void, intervalMs = 1500,
): () => void {
  let cancelled = false;
  let timer = 0;
  const tick = () => {
    getJob(runId)
      .then((j) => {
        if (cancelled) return;
        onTick(j);
        if (!TERMINAL_STATUSES.has(j.status)) timer = window.setTimeout(tick, intervalMs);
      })
      .catch((e) => { if (!cancelled) onError(e as Error); });
  };
  timer = window.setTimeout(tick, intervalMs);
  return () => { cancelled = true; window.clearTimeout(timer); };
}

// S9d6 run-now: manual trigger for a library's poster rotation instead of
// waiting for its cron schedule. Calls the same guarded job the cron path
// calls, synchronously -- returns quickly (ranks + submits/queues a handful
// of applies), no polling loop needed here unlike bulkRun above.
export interface PosterRotationRunResp {
  ok: boolean;
  reason?: string | null;
  rotated?: number;
  run_id?: string | null;
  queued?: string[];
}
// Repair for posters with two overlay layers: clears the library's poster locks, starts one apply.
export const rebuildPosters = (library: string) =>
  j<{ job_id: string | null; unlocked: number; queued: boolean }>(`/api/libraries/${enc(library)}/posters/rebuild`, { method: 'POST' });
export const runPosterRotationNow = (library: string) =>
  j<PosterRotationRunResp>(`/api/libraries/${enc(library)}/poster-rotation/run`, { method: 'POST' });

export interface BulkRunResultEntry {
  item_id: string; run_id: string | null; queued: boolean; error?: string;
}
export interface BulkRunResp { results: BulkRunResultEntry[] }
// Library page bulk selection (SPEC_S14_UI.md S13d). One POST /api/runs per
// item would race every item after the first into a 409 -- the single run
// slot only ever holds one run. This is the real multi-item mechanism
// (POST /api/items/bulk-run), not a client-side retry loop against a
// 409-raising endpoint.
export const bulkRun = (action: 'plan' | 'apply', itemIds: string[], library?: string) =>
  j<BulkRunResp>('/api/items/bulk-run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action, item_ids: itemIds, library }),
  });

// ---- S10a: library health scanner (SPEC_S10 §E) ----

/** Start a scan. It is a run like plan/apply: one slot, one job log. */
export const startScan = (library?: string, tier = 1) =>
  j<RunResp>('/api/runs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ action: 'scan', library, tier }),
  });

// ---- S11a: Activity Center (SPEC_S11 §B) ----

export const getActivity = (opts?: {
  limit?: number; offset?: number; status?: string; action?: string;
}) => {
  const params = new URLSearchParams();
  if (opts?.limit != null) params.set('limit', String(opts.limit));
  if (opts?.offset != null) params.set('offset', String(opts.offset));
  if (opts?.status) params.set('status', opts.status);
  if (opts?.action) params.set('action', opts.action);
  const qs = params.toString();
  return j<ActivityResp>(`/api/activity${qs ? `?${qs}` : ''}`);
};

// ---- S11c: Backup & Restore (SPEC_S11 §D) ----

/** The bundle is the request BODY (no multipart dependency anywhere). */
const ZIP = { 'Content-Type': 'application/zip' };

export const backupExportUrl = (includeScan: boolean) =>
  `${BASE}/api/backup/export${includeScan ? '?include_scan=true' : ''}`;

export const getBundles = () => j<BundlesResp>('/api/backup/bundles');

export const snapshotBackup = (includeScan: boolean) =>
  j<{ bundle: string; bytes: number; pruned: string[] }>(
    `/api/backup/snapshot${includeScan ? '?include_scan=true' : ''}`,
    { method: 'POST' });

export const deleteBundle = (name: string) =>
  j<{ deleted: string }>(`/api/backup/bundles/${enc(name)}`, { method: 'DELETE' });

export const inspectBundleFile = (file: File | Blob) =>
  j<InspectResp>('/api/backup/inspect', { method: 'POST', headers: ZIP, body: file });

export const inspectStoredBundle = (name: string) =>
  j<InspectResp>('/api/backup/inspect', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ bundle: name }),
  });

export const restoreBundleFile = (file: File | Blob, mode: string) =>
  j<RestoreResp>(`/api/backup/restore?confirm=true&mode=${enc(mode)}`,
    { method: 'POST', headers: ZIP, body: file });

export const restoreStoredBundle = (name: string, mode: string) =>
  j<RestoreResp>('/api/backup/restore', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ bundle: name, mode, confirm: true }),
  });

export const retryRun = (runId: string) =>
  j<RunResp & { action: string; scope: string | null }>(
    `/api/activity/${enc(runId)}/retry`, { method: 'POST' });

export const undoRun = (runId: string) =>
  j<RunResp>(`/api/activity/${enc(runId)}/undo`, { method: 'POST' });

export const dropQueuedItem = (itemId: string) =>
  j<{ dropped: string }>(`/api/activity/queued/items/${enc(itemId)}`,
    { method: 'DELETE' });

export const dropQueuedLibrary = (action: string, library: string, tier = 1) =>
  j<{ dropped: unknown }>(
    `/api/activity/queued/libraries/${enc(action)}/${enc(library)}?tier=${tier}`,
    { method: 'DELETE' });

// Drops every pending item/library run in one call -- a bulk fix can queue
// far more than dropping them one at a time (dropQueuedItem above) is a
// realistic way to undo. Never touches whatever is actively running.
export const clearQueuedRuns = () =>
  j<{ dropped: number }>('/api/activity/queued', { method: 'DELETE' });

// Force-releases the single run slot (operator-requested 2026-11-10: a
// stuck apply left no way past it). NOT a real cancellation -- the
// worker has no cancellation point and may keep running in the
// background; this only frees the slot and marks the run's row 'error'.
export const cancelActiveRun = () =>
  j<{ cancelled: string }>('/api/activity/active/cancel', { method: 'POST' });
export const getLatestScan = () => j<LatestScanResp>('/api/scans/latest');

// S12d: {library: {breakdown: {label: count}}} for one scan.
export interface ScanStats { libraries: Record<string, Record<string, Record<string, number>>> }
export const getScanStats = (scanId: string) => j<ScanStats>(`/api/scans/${enc(scanId)}/stats`);

export const getFindings = (
  scanId: string,
  opts?: { library?: string; severity?: string; check?: string; limit?: number; offset?: number },
) => {
  const params = new URLSearchParams();
  if (opts?.library) params.set('library', opts.library);
  if (opts?.severity) params.set('severity', opts.severity);
  if (opts?.check) params.set('check', opts.check);
  if (opts?.limit != null) params.set('limit', String(opts.limit));
  if (opts?.offset != null) params.set('offset', String(opts.offset));
  const qs = params.toString();
  return j<FindingsResp>(`/api/scans/${enc(scanId)}/findings${qs ? `?${qs}` : ''}`);
};

export const fixFindings = (scanId: string, findingIds: number[]) =>
  j<FixResp>(`/api/scans/${enc(scanId)}/fix`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ finding_ids: findingIds }),
  });

// One paced background run that repairs every series an older Finmeta
// locked in Jellyfin (metadata.locked_by_finmeta) -- routes_scans.unlock_all.
export const unlockAllLocked = (scanId: string) =>
  j<{ submitted: FixResp['submitted']; series: number }>(
    `/api/scans/${enc(scanId)}/unlock-all`, { method: 'POST' });

// routes_scans.py's MAX_FIX_ITEMS -- the backend 422s a single request
// whose DISTINCT items (not finding rows) exceed this. A library with a
// few thousand items can easily produce >50 fixable findings in one go
// (operator hit "153 > 50" on a real deployment), so any bulk "fix all"
// must chunk instead of sending every id in one request.
const MAX_FIX_ITEMS = 50;

// Splits findings into request-sized batches by DISTINCT item_id (not
// finding count -- one item can carry several findings, e.g. missing both
// poster and backdrop, and those must land in the same batch so the
// per-item fix isn't split across two requests), then submits each batch
// in turn and merges the results as if it were one call.
export async function fixFindingsBatched(
  scanId: string, findings: { id: number; item_id: string | null; fix_kind?: string }[],
): Promise<FixResp> {
  const batches: number[][] = [];
  // unlock_refresh is exempt from MAX_FIX_ITEMS and becomes ONE background
  // run -- split across batches, every batch after the first would hit
  // "a run is already in progress".
  const unlock = findings.filter((f) => f.fix_kind === 'unlock_refresh').map((f) => f.id);
  if (unlock.length > 0) batches.push(unlock);
  let current: number[] = [];
  let currentItems = new Set<string>();
  for (const f of findings) {
    if (f.fix_kind === 'unlock_refresh') continue;
    const itemId = f.item_id ?? `__none__${f.id}`;
    const wouldGrow = !currentItems.has(itemId);
    if (wouldGrow && currentItems.size >= MAX_FIX_ITEMS && current.length > 0) {
      batches.push(current);
      current = [];
      currentItems = new Set();
    }
    current.push(f.id);
    currentItems.add(itemId);
  }
  if (current.length > 0) batches.push(current);

  const merged: FixResp = { submitted: [], not_fixable: [], unknown: [], no_better: [], no_source: [] };
  for (const batch of batches) {
    const r = await fixFindings(scanId, batch);
    merged.submitted.push(...r.submitted);
    merged.not_fixable.push(...r.not_fixable);
    merged.unknown.push(...r.unknown);
    merged.no_better!.push(...(r.no_better ?? []));
    merged.no_source!.push(...(r.no_source ?? []));
  }
  return merged;
}

export const ignoreFindings = (scanId: string, findingIds: number[]) =>
  j<{ ignored: number }>(`/api/scans/${enc(scanId)}/ignore`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ finding_ids: findingIds }),
  });

export const clearIgnores = () =>
  j<{ cleared: number }>('/api/scan-ignores', { method: 'DELETE' });

export const deleteScan = (scanId: string) =>
  j<{ deleted: string }>(`/api/scans/${enc(scanId)}`, { method: 'DELETE' });

export interface ServiceStatusEntry {
  name: string; label: string; enabled: boolean;
  ok: boolean | null; latency_ms: number | null; error: string | null;
}
export interface ServicesStatusResp { services: ServiceStatusEntry[]; ttl_seconds: number }
// Cached server-side (5 min) -- safe to call on every Overview mount without
// pinging TMDb/Fanart/Jellyfin/etc. each time (SPEC_S14_UI.md Services card).
export const getServicesStatus = () => j<ServicesStatusResp>('/api/services/status');

// Build a proxy URL from a plan source_ref (the browser never calls
// TMDb/fanart directly — every byte goes through /api/proxy). The token is
// base64url("<kind>|<ref>"), matching backend/finmeta/api/proxy.py.
export function proxyUrl(kind: string, ref: string): string {
  const raw = `${kind}|${ref}`;
  const b64 = btoa(raw);
  const b64url = b64.replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `${BASE}/api/proxy/${b64url}`;
}

// The rendered-overlay bytes for a poster FileWrite's content_sha256 (see
// GET /api/proxy/overlay/{digest}) -- NOT the same image proxyUrl(kind,
// source_ref) would fetch: source_ref deliberately stays pointed at the
// PRE-overlay original (O7, engine.overlay.overlay_file_write), so that
// route alone always showed the un-overlaid candidate, never what Apply
// actually writes.
export function overlayProxyUrl(digest: string): string {
  return `${BASE}/api/proxy/overlay/${digest}`;
}

// One of an item's OWN current Jellyfin images (poster/backdrop/logo/
// landscape), proxied so the browser never needs the Jellyfin URL or API
// key. SPEC_S14_UI.md decision D8: used by the Library poster grid --
// deliberately NOT the candidates path (getCandidates), which does TMDb
// matching per item and is far too slow for a grid of hundreds of items.
//
// maxWidth defaults to a grid-thumbnail size (2x a ~160px CSS tile) so
// Jellyfin downscales server-side -- without it, every tile in a grid of
// hundreds fetched the original file, often several MB (operator-reported
// general slowness loading images). Pass null to get the real
// full-resolution image.
export function itemImageUrl(
  itemId: string, kind: 'poster' | 'backdrop' | 'logo' | 'landscape', maxWidth: number | null = 320,
  tag?: string | null,
): string {
  const w = maxWidth != null ? `&maxWidth=${maxWidth}` : '';
  // `tag` is Jellyfin's own ImageTag (ItemLightView.poster_tag) -- the
  // backend serves this URL with a long Cache-Control max-age, which is
  // only safe because the tag changes whenever the underlying image does.
  // Without it, two different images at the same item+kind share one URL
  // forever (see routes_core.py's item_image docstring, 2026-11-15).
  const t = tag ? `&tag=${enc(tag)}` : '';
  return `${BASE}/api/items/${enc(itemId)}/image?kind=${kind}${w}${t}`;
}

export function findFile(files: { kind: string; source_ref: string }[], kind: string) {
  return files.find((f) => f.kind === kind) ?? null;
}


// ---- S9a: auth + settings APIs ----

export const getAuthStatus = () => j<AuthStatus>('/api/auth/status');

export const setupPassword = (password: string) =>
  j('/api/auth/setup', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ password }),
  });

export const login = (username: string, password: string) =>
  j('/api/auth/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  });

export const logout = () =>
  j('/api/auth/logout', { method: 'POST' });

export const updateAccount = (body: {
  current_password: string;
  new_username?: string;
  new_password?: string;
}) =>
  j('/api/auth/account', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });

export const getSecrets = () => j<SecretsResp>('/api/secrets');

export const putSecret = (name: string, value: string) =>
  j(`/api/secrets/${enc(name)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ value }),
  });

export const deleteSecret = (name: string) =>
  j(`/api/secrets/${enc(name)}`, { method: 'DELETE' });

export const testService = (name: string) =>
  j<ServiceTestResult>(`/api/services/${enc(name)}/test`, { method: 'POST' });

/** 2.4: one sample file per server library, looked up under Finmeta's mounts. Saves nothing. */
export interface PathDetectRow {
  library: string;
  server_path: string | null;
  status: 'mapped' | 'found' | 'not_found' | 'no_items' | 'error';
  suggestion: { jellyfin: string; local: string } | null;
  size_checked: boolean;
}
export const detectPathMappings = () =>
  j<{ libraries: PathDetectRow[] }>('/api/path-mappings/detect', { method: 'POST' });

/** 2.4 notifications: each channel's last send result since start, and a test send. */
export interface NotifyStatus { ok: boolean; at: string; error: string | null; }
export const getNotificationStatus = () =>
  j<{ channels: Record<string, NotifyStatus> }>('/api/notifications/status');
export const testNotification = (channel: string) =>
  j<{ ok: boolean; error: string | null }>('/api/notifications/test', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ channel }),
  });

/** S15 D1: side-by-side comparison of a duplicate group's files (read-only). */
export type DuplicateCompare = {
  files: { item_id: string; item_name: string; path: string | null; exists: boolean;
           size: number | null; mtime: number | null; radarr_tracked: string[] }[];
  rows: { key: string; label: string; values: string[]; differs: boolean }[];
  warnings: string[];
};
export const compareDuplicates = (itemIds: string[]) =>
  j<DuplicateCompare>('/api/duplicates/compare', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ item_ids: itemIds }),
  });

/** S15 D2: removing ONE duplicate file -- preview (checks + exact moves), then remove. */
export type DuplicatePreview = {
  checks: { name: string; ok: boolean; detail: string }[];
  moves: { src: string; dst: string; leftover?: boolean }[];
  relocations: { src: string; dst: string }[];
  leftovers: string[];
  leftover_dir?: string;
  include_leftovers: boolean;
  mode?: 'same_folder' | 'no_radarr' | 'move_into_radarr_folder' | 'keep_in_radarr_folder' | '';
  radarr: { instance: string; movie_id: number; tracks_removed_file: boolean }[];
  token: string | null;
  can_execute: boolean;
  dry_run: boolean;
};
export type DupTrashEntry = {
  id: string; created: number; expires_at: number;
  status: 'moving' | 'trashed' | 'restored' | 'purged' | 'failed';
  remove: { path: string; size: number; item_name: string };
  keep: { path: string };
  moves: { src: string; dst: string }[];
  radarr: { instance: string; tracks_removed_file: boolean; handover?: string }[];
};
const postJson = <T,>(url: string, body: unknown) =>
  j<T>(url, { method: 'POST', headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(body) });
export const previewDuplicateRemoval = (itemIds: string[], removePath: string,
                                        includeLeftovers = false) =>
  postJson<DuplicatePreview>('/api/duplicates/preview', {
    item_ids: itemIds, remove_path: removePath, include_leftovers: includeLeftovers });
export const removeDuplicate = (itemIds: string[], removePath: string, token: string,
                                confirmName: string, includeLeftovers = false) =>
  postJson<DupTrashEntry>('/api/duplicates/remove', {
    item_ids: itemIds, remove_path: removePath, token, confirm_name: confirmName,
    include_leftovers: includeLeftovers });
export const getDuplicateTrash = () =>
  j<{ entries: DupTrashEntry[]; retention_days: number }>('/api/duplicates/trash');
export const restoreDuplicate = (id: string) =>
  postJson<DupTrashEntry>(`/api/duplicates/trash/${enc(id)}/restore`, {});
export const purgeDuplicate = (id: string, confirm: string) =>
  postJson<DupTrashEntry>(`/api/duplicates/trash/${enc(id)}/purge`, { confirm });
export const emptyDuplicateTrash = (confirm: string) =>
  postJson<{ purged: number }>('/api/duplicates/trash/empty', { confirm });

/** Whether a Sonarr/Radarr instance writes its own images into the media folders. */
export type ImageWriting = { enabled: boolean; consumers: string[] };
export const getImageWriting = (name: string) =>
  j<ImageWriting>(`/api/services/${enc(name)}/image-writing`);
export const setImageWriting = (name: string, enabled: boolean) =>
  j<ImageWriting>(`/api/services/${enc(name)}/image-writing`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ enabled }),
  });

export const getJellyfinWebhookStatus = () =>
  j<{ configured: boolean }>('/api/webhooks/jellyfin/status');
export const regenerateJellyfinWebhook = () =>
  j<{ url: string }>('/api/webhooks/jellyfin/regenerate', { method: 'POST' });
export const disableJellyfinWebhook = () =>
  j<{ deleted: boolean }>('/api/webhooks/jellyfin', { method: 'DELETE' });

// S9f1a-fix: test the TYPED form values before saving. The key is only used for
// this one request — never logged or stored by this call.
export interface ArrTestConfigBody {
  name: string; url: string; api_key: string; timeout: number; verify_ssl: boolean;
}
export const testArrConfig = (app: 'sonarr' | 'radarr', body: ArrTestConfigBody) =>
  j<ServiceTestResult>(`/api/services/${app}/test-config`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });

export const getHelp = () => j<HelpResp>('/api/help');

// ---- S9c8: logo packs (trademark logos are downloaded on demand at the user's request from the Kometa project; never shipped with Finmeta itself or committed to git) ----

export interface LogoPackDetail { name: string; installed: boolean; complete: boolean; have: number; total: number; missing: string[] }
export interface InstallLogoPackResp { pack: string; downloaded: number; skipped: number; failed: number; errors: {file:string,error:string}[]; note?: string }

export const logoPackStatus = (name: string) =>
  j<LogoPackDetail>(`/api/assets/logo-packs/${enc(name)}/status`);
export const installLogoPack = (name: string) =>
  j<InstallLogoPackResp>(`/api/assets/logo-packs/${enc(name)}/install`, { method: 'POST' });

export const getConfig = () =>
  j<{ yaml: string; parsed: any; gen: number; warnings?: { path: string; message: string; off?: string[] }[];
       server_capabilities?: string[] }>('/api/config');

// S9d1: K9 default format rules from the backend (single source of truth --
// the UI must not keep its own hardcoded copy).
export interface FormatRuleEntry { key: string; match: string; label: string; image: string; priority: number; enabled: boolean }
export const getDefaultFormatRules = () =>
  j<{ rules: Record<string, FormatRuleEntry[]> }>('/api/format-rules/defaults');

export const getPreviousConfig = () => j<{ parsed: any }>('/api/config/previous');

export const undoConfig = () => j('/api/config/undo', { method: 'POST' });

export const putConfig = (yaml: string) =>
  j('/api/config', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ yaml }),
  });

export const getProviders = () => j<ProvidersResp>('/api/providers');

export interface RatingSourceField {
  name: string;
  label: string;
  providers: string[];
  available?: string[];
}

export interface RatingSourcesResp {
  fields: RatingSourceField[];
  enabled_by_name: Record<string, boolean>;
}

export const getRatingSources = () => j<RatingSourcesResp>('/api/rating-sources');

// ---- Overlay editor (S9 §D) ---------------------------------------------
export interface OverlaysPreset { name: string; description?: string; style: any }
export interface OverlaysUserStyle { name: string; style: any }
export interface OverlaysResp {
  presets: OverlaysPreset[];
  user_styles: OverlaysUserStyle[];
  base_style?: Record<string, unknown>;
}
export const getOverlays = () => j<OverlaysResp>('/api/overlays');

export interface FormatRuleMatch { key: string; label: string }
export interface OverlayPreviewEntry {
  item_id: string; image?: string; error?: string; samples?: string[];
  /** Where each drawn badge landed, in natural px of `image` (absent key = not drawn). */
  layout?: { key: string; x: number; y: number; w: number; h: number; push_x?: number; push_y?: number; home_y?: number; ghost?: boolean }[];
  size?: [number, number];
  /** Client-side only: the element offsets the request for this preview was sent with. */
  sentOffsets?: Record<string, { x: number; y: number; size?: number }>;
  /** S9d4c: the EXACT pre-compositing candidate "image" was rendered from,
   * as a data URL -- show this as "Base image" so it's guaranteed to match
   * "With overlay" (they used to come from two independently-selected
   * candidates, confusing operators into thinking overlays "weren't
   * applying" when really two different posters were being compared). */
  base_image?: string;
  rating_sources?: Record<string, string>;
  format_rule_matches?: { resolution: FormatRuleMatch | null; dynamic_range: FormatRuleMatch | null; audio: FormatRuleMatch | null };
}
export function previewOverlay(style: Record<string, unknown>, itemIds: string[], sampleData = false, profile?: string | null): Promise<{previews: OverlayPreviewEntry[]}> {
  // S9d4c: the preview can involve slow external fetches (TMDb etc.) and had
  // no timeout, so a hung upstream call left the UI stuck on "rendering…"
  // forever with no error. 25s is generous but bounded.
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 25000);
  return fetch(`${BASE}/api/overlays/preview`, {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({style, item_ids:itemIds, sample_data:sampleData, ...(profile ? { profile } : {})}),
    signal: controller.signal,
  }).then(async (r) => { if(!r.ok){const t=await r.text(); throw new Error(`HTTP ${r.status}: ${t}`);} return r.json(); })
    .catch((e: any) => {
      if (e?.name === 'AbortError') throw new Error('preview timed out after 25s');
      throw e;
    })
    .finally(() => clearTimeout(timeout));
}

// ---- S9d2: library profiles + seeded sample + bulk apply ------------------

export interface JfLibrary {
  id: string; name: string; collection_type: string; locations: string[];
  configured: boolean; enabled: boolean; overlay_profile: string | null;
}
export interface JfLibrariesResp { libraries: JfLibrary[] }
export const getJellyfinLibraries = () => j<JfLibrariesResp>('/api/jellyfin/libraries');

export interface ProfileYamlCheck { ok: boolean; name: string }
export const checkProfileYaml = (name: string, yamlText: string) =>
  j<ProfileYamlCheck>(`/api/profiles/${enc(name)}/yaml`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ yaml: yamlText }),
  });

export function saveOverlay(name: string, style: Record<string, unknown>): Promise<{ok:boolean,name:string,gen:number}> {
  return fetch(`${BASE}/api/overlays/${encodeURIComponent(name)}`, {
    method:'PUT', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({name, style}),
  }).then(async (r)=>{ if(!r.ok){const b= await r.json().catch(()=>null); const d=b&&b.detail?String(b.detail):`HTTP ${r.status}`;throw new Error(d);} return r.json();});
}

// S9d3: image packs (GET /api/packs) — pack list with categories and missing images.
export interface PackCategoryDef {
  matcher: string;
  keys?: string[];
  regex?: string | null;
  field?: string | null;
  tiers?: Record<string, string> | null;
}
export interface ImagePackInfo {
  name: string;
  description?: string | null;
  categories: Record<string, PackCategoryDef>;
  missing_images: string[];
  warnings: string[];
  valid: boolean;
  error?: string | null;
}
export interface PacksResp { packs: ImagePackInfo[]; packs_dir: string }
export const getPacks = () => j<PacksResp>('/api/packs');
export const deletePack = (name: string) =>
  j<{ ok: boolean; name: string }>(`/api/packs/${enc(name)}`, { method: 'DELETE' });
// 2026-11-01: the only way to start a new pack now that Kometa overlay-import
// is gone -- writes a pack.yml pre-filled with K9's own format_rule keys for
// the chosen categories (default: all three) so it resolves as soon as
// matching images are dropped in. See docs/BADGE_PACKS.md.
export const scaffoldPack = (name: string, categories?: string[]) =>
  j<ImagePackInfo>('/api/packs/scaffold', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(categories ? { name, categories } : { name }),
  });

// S9f2: built-in preset collections (seasonal + chart) catalog.
export interface CollectionPresetInfo {
  id: string;
  label: string;
  description: string;
  library_type: 'movies' | 'tvshows' | 'both';
  kind: 'seasonal_adaptive' | 'chart' | 'studio' | 'franchise' | 'tv_status' | 'award' | 'network';
  group?: string | null;
}
export interface SeasonalHolidayInfo {
  id: string; label: string; start: [number, number]; end: [number, number];
  source: string; kometa_source: boolean;
}
export const getCollectionPresets = () =>
  j<{ presets: CollectionPresetInfo[]; holidays: SeasonalHolidayInfo[]; poster_design?: number;
     aliases?: Record<string, string> }>('/api/collection-presets');



// ---- collection manager: every Jellyfin collection (routes_collections.py) ----
export interface JfCollection {
  id: string; name: string; child_count: number | null; managed: boolean;
  has_image: boolean; image_tag: string | null;
}
export interface JfCollectionItem { id: string; name: string; type: string; year: number | null; }
const jsonBody = (method: string, body: unknown): RequestInit =>
  ({ method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
export const getJfCollections = () => j<{ collections: JfCollection[] }>('/api/collections');
export const getJfCollectionItems = (id: string) =>
  j<{ items: JfCollectionItem[] }>(`/api/collections/${enc(id)}/items`);
export const createJfCollection = (name: string, ids: string[] = []) =>
  j<{ ok: boolean; id: string | null }>('/api/collections', jsonBody('POST', { name, ids }));
export const editJfCollectionItems = (id: string, add: string[], remove: string[]) =>
  j<{ ok: boolean }>(`/api/collections/${enc(id)}/items`, jsonBody('POST', { add, remove }));
export const deleteJfCollection = (id: string) =>
  j<{ ok: boolean }>(`/api/collections/${enc(id)}`, { method: 'DELETE' });
export const setJfCollectionPoster = (id: string, file: File) =>
  j<{ ok: boolean }>(`/api/collections/${enc(id)}/poster`,
    { method: 'PUT', headers: { 'Content-Type': file.type || 'application/octet-stream' }, body: file });
export const setJfCollectionManaged = (id: string, managed: boolean) =>
  j<{ ok: boolean }>(`/api/collections/${enc(id)}/managed`, jsonBody('PUT', { managed }));

// ---- fix a wrong match, and before/after of a plan ----
export interface MatchSearch {
  query: string; server_id: string; fixed_id: string | null;
  results: { tmdb_id: number; title: string; year: string; overview: string; poster: string | null }[];
}
export const searchMatch = (id: string, q: string) =>
  j<MatchSearch>(`/api/items/${enc(id)}/match?q=${enc(q)}`);
export const fixMatch = (id: string, tmdbId: number) =>
  j<{ ok: boolean }>(`/api/items/${enc(id)}/match`, jsonBody('PUT', { tmdb_id: tmdbId }));
export const forgetMatch = (id: string) =>
  j<{ ok: boolean }>(`/api/items/${enc(id)}/match`, { method: 'DELETE' });
export interface PlanPosters {
  total: number;
  posters: { item_id: string; name: string; library: string | null; sha256: string; source_ref: string }[];
}
export const getPlanPosters = (runId: string, limit: number) =>
  j<PlanPosters>(`/api/runs/${enc(runId)}/posters?limit=${limit}`);

// ---- playlists and film series (routes_collections.py, lists_router) ----
/** 3.0: `proposal` is null for a plain answer. Nothing is saved or started by asking. */
export interface AssistantAnswer {
  reply: string;
  action: 'collection' | 'playlist' | 'plan' | 'scan' | 'fix_matches' | 'title' | 'answer';
  proposal: {
    name?: string; library?: string | null; filter?: Record<string, unknown>; limit?: number; sort?: string;
    // action "title": corrections for one title
    item_id?: string; current?: Record<string, FieldValue>; fields?: Record<string, FieldValue>;
    match?: MatchSearch['results'][number] | null; why?: string; not_written?: string | null;
  } | null;
}
export interface AssistantMessage { role: 'user' | 'assistant'; text: string }
export const askAssistant = (text: string, history: AssistantMessage[] = []) =>
  j<AssistantAnswer>('/api/assistant', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ text, history }),
  });
export interface ReviewDecision {
  item_id: string; item_name: string; finding_ids: number[]; do: 'match' | 'fix' | 'ignore' | 'advice';
  why: string; sure: boolean; match: MatchSearch['results'][number] | null;
}
/** What the assistant would do with the findings about one title. Changes nothing. */
export const reviewFindings = (scanId: string, findingIds: number[]) =>
  j<{ decisions: ReviewDecision[] }>(`/api/assistant/review/${enc(scanId)}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ finding_ids: findingIds }),
  });
export const getAssistantModels = () => j<{ models: string[] }>('/api/assistant/models');

export interface ServerRow {
  id: string; path: string | null; name: string; type: string | null; url: string | null; error: string | null;
  dry_run: boolean | null; libraries: number; active: boolean; score: number | null;
}
export const getServers = () => j<{ current: string; servers: ServerRow[] }>('/api/servers');
export const addServer = (body: { name: string; type: string; url: string; api_key: string; silo_api_url: string | null }) =>
  j<{ id: string; path: string }>('/api/servers', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  });
export const renameServer = (id: string, name: string) =>
  j(`/api/servers/${enc(id)}`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }),
  });
export const removeServer = (id: string) =>
  j<{ moved_to: string }>(`/api/servers/${enc(id)}`, { method: 'DELETE' });

export const getPlaylistUsers = () => j<{ users: string[] }>('/api/playlists/users');
export interface Franchise { id: number; name: string; owned: number[]; films?: FranchiseFilm[]; }
export interface FranchiseFilm { id: number; title: string; release_date: string; released: boolean; }
/** ``last``: what the server answered last time, at once and marked ``kept`` (a fresh answer if there is none). */
export const getFranchises = (last: boolean) =>
  j<{ franchises: Franchise[]; unknown: number; kept?: boolean }>(`/api/franchises${last ? '?kept=1' : ''}`);
export const getFranchiseFilms = (id: number) => j<{ films: FranchiseFilm[] }>(`/api/franchises/${id}`);
export interface RadarrTarget {
  name: string; profiles: { id: number; name: string }[]; folders: string[]; tmdb_ids: number[]; error: string;
  files?: Record<number, string>;  // per TMDb id: what is downloaded, in one line
}
export const getRadarrTargets = (last: boolean) =>
  j<{ radarrs: RadarrTarget[]; dry_run: boolean; kept?: boolean }>(`/api/franchises/radarr${last ? '?kept=1' : ''}`);
export const addFilmToRadarr = (body: {
  radarr: string; tmdb_id: number; quality_profile_id: number; folder: string; search: boolean;
}) => j<{ added: boolean; searching?: boolean }>('/api/franchises/radarr', {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
});

export interface Alert {
  id: number; kind: string; title: string; detail: string; link: string | null;
  first_at: string; last_at: string; count: number; read: boolean;
}
export interface WhatsNewVersion {
  version: string; date: string; summary: string; sections: Record<string, string[]>;
}
export const getAlerts = () => j<{ unread: number; items: Alert[] }>('/api/alerts');
export const markAlertsRead = (ids?: number[]) =>
  j<{ marked: number }>('/api/alerts/read', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ids: ids ?? null }),
  });
export const getWhatsNew = () => j<{ current: string; versions: WhatsNewVersion[] }>('/api/whats-new');
