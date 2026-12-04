import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  getSecrets, putSecret, deleteSecret, testService, testArrConfig, getHelp, detectPathMappings,
  getNotificationStatus, testNotification,
  getImageWriting, setImageWriting,
  getConfig, putConfig, logout, getProviders, getRatingSources,
  getJellyfinWebhookStatus, regenerateJellyfinWebhook, disableJellyfinWebhook,
} from '../api';
import type { ArrTestConfigBody, NotifyStatus, PathDetectRow } from '../api';
import * as YAML from 'js-yaml';
import OverlaysEditor from './OverlaysEditor';
import ProfilesPanel from './ProfilesPanel';
import SchedulesPanel from './SchedulesPanel';
import TrendingPanel from './TrendingPanel';
import CollectionsPanel from './CollectionsPanel';
import { refreshServerInfo } from '../serverCaps';
import type { RatingSourcesResp } from '../api';
import type {
  HelpResp, Provider, SecretView, SecretsResp, ServiceTestResult,
} from '../types';

interface Props {
  onBack: () => void;
  /** S9d4c Fase A step 4: open straight to a tab (+ preselected Overlays
   * library) — used by PreviewPane's "Edit overlay profile" link. */
  initialTab?: Tab;
  initialOverlayLibrary?: string | null;
  /** 2026-11-09, operator-requested: these tabs are 100% redundant once the
   * modern shell's own Profiles/Automation/Overlay Studio pages exist (same
   * shared panels and components, SPEC_S14_UI.md §4b) -- SettingsShell.tsx
   * (the only modern caller) passes this; LegacyApp.tsx never does, so
   * legacy is unaffected. Overlays joined last, once the Studio reached
   * parity (base settings/per-element fine-tuning/format rules/named
   * styles) -- see REDUNDANT_TABS below and OverlaysPage.tsx's header
   * comment for the full history. */
  hideRedundantTabs?: boolean;
}

type Tab = 'general' | 'local' | 'external' | 'secrets' | 'ratings' | 'overlays' | 'libraries' | 'schedules' | 'trending' | 'collections' | 'notifications' | 'advanced';

// SPEC_S13.md S13b item 1: cross-category search over GET /api/help's config
// entries. help keys are dotted paths from help.py's iter_config_fields walk
// (e.g. "status_overlay.date_style") -- "provider.*"/"feature.*"/"secret.*"
// keys are merged in by build_help() from OTHER registries and are not
// config fields, so they're excluded by checking the first segment below.
// Mapping is first-segment -> tab, 'sources.local' special-cased (it renders
// under Local services, not alongside the other "sources" entries which are
// all External services), unmapped segments fall back to 'advanced' (the raw
// YAML editor reaches every field, so it's a safe universal landing spot).
const SEARCH_EXCLUDED_PREFIXES = new Set(['provider', 'feature', 'secret']);
const TAB_FOR_SEGMENT: Record<string, Tab> = {
  dry_run: 'general', language: 'general', artwork_language_fallback: 'general',
  artwork_selection: 'general', artwork_write_method: 'general',
  backup_retention_days: 'general', status_overlay: 'general', path_mappings: 'general',
  server: 'local', media_apps: 'local',
  sources: 'external',
  overlays: 'overlays',
  libraries: 'libraries',
  schedules: 'schedules',
  trending: 'trending',
  collections: 'collections', collection_presets: 'collections',
  notifications: 'notifications',
};
function tabForHelpKey(key: string): Tab {
  if (key === 'sources.local' || key.startsWith('sources.local.')) return 'local';
  const seg = key.split('.')[0];
  return TAB_FOR_SEGMENT[seg] ?? 'advanced';
}

const TABS: { id: Tab; label: string }[] = [
  { id: 'general', label: 'General' },
  { id: 'local', label: 'Local services' },
  { id: 'external', label: 'External services' },
  { id: 'secrets', label: 'Secrets' },
  { id: 'ratings', label: 'Rating sources' },
  { id: 'overlays', label: 'Overlays' },
  { id: 'libraries', label: 'Libraries' },
  { id: 'schedules', label: 'Schedules' },
  { id: 'trending', label: 'Trending' },
  { id: 'collections', label: 'Collections' },
  { id: 'notifications', label: 'Notifications' },
  { id: 'advanced', label: 'Advanced' },
];

function HelpIcon({ help }: { help?: string }) {
  const [open, setOpen] = useState(false);
  if (!help) return null;
  return (
    <span className="help-icon" onClick={(e) => { e.stopPropagation(); setOpen(!open); }}>
      (i)
      {open && <span className="help-pop" dangerouslySetInnerHTML={{ __html: help.replace(/\n/g, '<br/>') }} />}
    </span>
  );
}

// Patch one dotted path in the parsed config object (immutable update) and
// return the new object. Used by the Local services / External services tabs
// to edit individual fields without touching the raw YAML editor.
function patchParsed(parsed: any, pathParts: string[], value: any): any {
  const clone = structuredClone(parsed);
  let cur = clone;
  for (let i = 0; i < pathParts.length - 1; i++) {
    if (cur[pathParts[i]] == null) cur[pathParts[i]] = {};
    cur = cur[pathParts[i]];
  }
  cur[pathParts[pathParts.length - 1]] = value;
  return clone;
}

interface ConfigDiffEntry { path: string; before: unknown; after: unknown; change: 'add' | 'remove' | 'update' }

// SPEC_S13.md S13b item 4 ("save-time diff ... the config PUT path can show
// it"): a plain object-diff over the two parsed YAML docs, flattened to
// dotted leaf paths. Arrays are compared as whole leaf values (an element
// reordered or added anywhere inside one shows as that whole array
// changing) rather than diffed element-by-element -- config arrays here
// (path_mappings, trending.lists, media_apps instances...) are short lists
// of small objects, and a leaf-level line like "trending.lists: [...] ->
// [...]" is still a meaningful, honest "this is what changed" signal.
function flattenLeaves(obj: unknown, prefix = '', out: Map<string, unknown> = new Map()): Map<string, unknown> {
  if (obj !== null && typeof obj === 'object' && !Array.isArray(obj)) {
    const entries = Object.entries(obj as Record<string, unknown>);
    if (entries.length === 0) { out.set(prefix || '(root)', obj); return out; }
    for (const [k, v] of entries) flattenLeaves(v, prefix ? `${prefix}.${k}` : k, out);
    return out;
  }
  out.set(prefix || '(root)', obj);
  return out;
}

function diffConfigs(before: unknown, after: unknown): ConfigDiffEntry[] {
  const beforeLeaves = flattenLeaves(before);
  const afterLeaves = flattenLeaves(after);
  const paths = new Set([...beforeLeaves.keys(), ...afterLeaves.keys()]);
  const out: ConfigDiffEntry[] = [];
  for (const path of paths) {
    const hasBefore = beforeLeaves.has(path);
    const hasAfter = afterLeaves.has(path);
    const b = beforeLeaves.get(path);
    const a = afterLeaves.get(path);
    if (hasBefore && !hasAfter) out.push({ path, before: b, after: undefined, change: 'remove' });
    else if (!hasBefore && hasAfter) out.push({ path, before: undefined, after: a, change: 'add' });
    else if (JSON.stringify(b) !== JSON.stringify(a)) out.push({ path, before: b, after: a, change: 'update' });
  }
  return out.sort((x, y) => x.path.localeCompare(y.path));
}

function diffValueText(v: unknown): string {
  if (v === undefined) return '(unset)';
  if (typeof v === 'string') return v || '""';
  return JSON.stringify(v);
}

// SPEC_S13.md S13b item 3: re-applies a field's Pydantic default (never a
// hand-written list -- GET /api/help's config entries now carry has_default/
// default straight from the model). Omitted entirely for required fields.
function ResetButton({ onClick }: { onClick: () => void }) {
  return (
    <button type="button" className="btn btn-ghost btn-reset" title="Reset to default" onClick={onClick}>
      ↺
    </button>
  );
}

function ConfigField({
  label, help, value, onChange, type = 'text', placeholder, onReset, min, max,
}: {
  label: string; help?: string; value: any;
  onChange: (v: string) => void; type?: string; placeholder?: string;
  onReset?: () => void; min?: number; max?: number;
}) {
  // Text is saved on blur/Enter, not per keystroke: `value` only changes after the config
  // PUT returns, so a controlled input reverted mid-typing and threw the caret to the end.
  const saved = value == null ? '' : String(value);
  const [draft, setDraft] = useState(saved);
  useEffect(() => setDraft(saved), [saved]);
  const commit = () => { if (draft !== saved) onChange(draft); };
  return (
    <div className="field-row">
      <label className="field-label">
        {label} <HelpIcon help={help} />
        {onReset && <ResetButton onClick={onReset} />}
      </label>
      {type === 'checkbox' ? (
        <input
          type="checkbox"
          checked={Boolean(value)}
          onChange={(e) => onChange(e.target.checked ? 'true' : 'false')}
        />
      ) : (
        <input
          className="login-input config-input"
          type={type}
          min={min}
          max={max}
          value={draft}
          placeholder={placeholder}
          onChange={(e) => setDraft(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => { if (e.key === 'Enter') commit(); }}
        />
      )}
    </div>
  );
}

const SERVER_NAMES: Record<string, string> = { jellyfin: 'Jellyfin', emby: 'Emby', silo: 'Silo' };
/** Display name of the configured media server (server.type). */
const serverName = (cfg: any): string => SERVER_NAMES[cfg?.server?.type] ?? 'Jellyfin';

function SecretField({
  secret, onSave, onDelete,
}: {
  secret: SecretView;
  onSave: (v: string) => Promise<boolean>;
  onDelete: () => void;
}) {
  const [val, setVal] = useState('');
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const save = async () => {
    if (!val) return;
    setErr(null);
    const ok = await onSave(val);
    if (ok) {
      setVal('');
      setMsg('Saved');
      setTimeout(() => setMsg(null), 2000);
    }
  };

  return (
    <div className="secret-field">
      <label className="field-label">
        {secret.short} <HelpIcon help={secret.help} />
      </label>
      <div className="secret-row">
        <input
          className="login-input secret-input"
          type="password"
          placeholder={secret.locked ? `set via ${secret.env_var}` : secret.hint || 'enter value'}
          value={val}
          disabled={secret.locked}
          onChange={(e) => setVal(e.target.value)}
        />
        {!secret.locked && (
          <button className="btn" onClick={save} disabled={!val}>Save</button>
        )}
        {secret.configured && !secret.locked && (
          <button className="btn" onClick={onDelete}>Clear</button>
        )}
      </div>
      {secret.locked && <div className="muted field-hint">Set via environment variable <code>{secret.env_var}</code></div>}
      {msg && <div className="field-msg ok">{msg}</div>}
      {err && <div className="field-msg err">{err}</div>}
    </div>
  );
}

function TestButton({ service }: { service: string }) {
  const [result, setResult] = useState<ServiceTestResult | null>(null);
  const [busy, setBusy] = useState(false);

  const test = async () => {
    setBusy(true);
    setResult(null);
    try {
      const r = await testService(service);
      setResult(r);
    } catch (e: any) {
      setResult({ ok: false, latency_ms: null, version: null, error: e.message });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="test-row">
      <button className="btn" onClick={test} disabled={busy}>
        {busy ? 'Testing…' : 'Test'}
      </button>
      {result && (
        <span className={`test-result ${result.ok ? 'ok' : 'err'}`}>
          {result.ok ? `✓ ${result.version ?? 'OK'} (${result.latency_ms}ms)` : `✗ ${result.error ?? 'failed'}`}
        </span>
      )}
    </div>
  );
}

function WebhookSection({ server }: { server: string }) {
  if (server !== 'Jellyfin' && server !== 'Emby') {
    return (
      <div className="field-row" style={{ flexDirection: 'column', alignItems: 'stretch', marginTop: 12 }}>
        <label className="field-label">Webhook (auto-apply on new content)</label>
        <div className="field-hint muted">
          Available with Jellyfin and Emby. With {server}, new content is picked up by the
          scheduled runs.
        </div>
      </div>
    );
  }
  return <JellyfinWebhookSection emby={server === 'Emby'} />;
}

function JellyfinWebhookSection({ emby }: { emby: boolean }) {
  const [configured, setConfigured] = useState<boolean | null>(null);
  const [freshUrl, setFreshUrl] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getJellyfinWebhookStatus().then((d) => setConfigured(d.configured)).catch(() => {});
  }, []);

  async function regenerate() {
    setBusy(true); setError(null);
    try {
      const d = await regenerateJellyfinWebhook();
      setFreshUrl(d.url);
      setConfigured(true);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function disable() {
    setBusy(true); setError(null);
    try {
      await disableJellyfinWebhook();
      setConfigured(false);
      setFreshUrl(null);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="field-row" style={{ flexDirection: 'column', alignItems: 'stretch', marginTop: 12 }}>
      <label className="field-label">
        Webhook (auto-apply on new content)
        <span className="muted" title={`${emby ? 'Emby' : 'Jellyfin'} can call Finmeta the moment a new movie or episode is added, instead of waiting for the next scheduled run.`}>ⓘ</span>
      </label>
      <div className="field-hint muted">
        {emby ? (
          <>
            In Emby, open Settings › Notifications › <strong>Webhooks</strong> (built in, no
            plugin needed), paste the URL below, set the request type to{' '}
            <strong>application/json</strong> and tick <strong>"New Media Added"</strong>.
            "Send Test Notification" should then show up in Finmeta's log as received.
          </>
        ) : (
          <>
            Requires Jellyfin's <strong>Webhook</strong> plugin: add a Generic destination with
            the URL below, enable "Item Added" for the libraries Finmeta manages, and tick{' '}
            <strong>"Send All Properties"</strong> — without it the plugin posts an empty body
            and nothing happens (no payload template is needed as long as that box is ticked).
          </>
        )}{' '}
        Only Movies/Episodes in a library with "Managed by Finmeta" on are applied; everything
        else is ignored. If a run is already in progress, the item is queued and applied right after.
      </div>
      {freshUrl && (
        <div className="field-msg ok" style={{ wordBreak: 'break-all' }}>
          {freshUrl}
          <div className="field-hint muted">Copy this now — it is shown only once. Paste it into
            {emby ? " Emby's webhook URL field." : " Jellyfin's webhook destination URL field."}</div>
        </div>
      )}
      <div className="secret-row">
        <button className="btn" onClick={() => void regenerate()} disabled={busy}>
          {configured ? 'Regenerate URL' : 'Generate webhook URL'}
        </button>
        {configured && (
          <button className="btn" onClick={() => void disable()} disabled={busy}>Disable</button>
        )}
        {configured !== null && !freshUrl && (
          <span className={`test-result ${configured ? 'ok' : 'err'}`}>
            {configured ? '✓ configured' : '✗ not configured'}
          </span>
        )}
      </div>
      {error && <div className="field-msg err">{error}</div>}
    </div>
  );
}

interface ArrInstance {
  name: string; url: string; api_key: string;
  timeout: number; verify_ssl: boolean; enabled: boolean;
}

function MediaAppInstances({ app, label, helpKey, instances, validKey, onSaveList }: {
  app: 'sonarr' | 'radarr'; label: string; helpKey?: string;
  instances: ArrInstance[];
  /** S9d2-fix2 step 6a: whether an api_key reference names a valid secret. */
  validKey: (name: string) => boolean;
  /** Persist the new list (add or edit). Returns a validation error message
   *  (e.g. duplicate name) or null on success. */
  onSaveList: (list: ArrInstance[]) => Promise<string | null>;
}) {
  const [form, setForm] = useState<ArrInstance | null>(null); // null = not editing
  const [editingName, setEditingName] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const openAdd = () => {
    setEditingName(null);
    setForm({ name: '', url: '', api_key: '', timeout: 30, verify_ssl: true, enabled: true });
    setErr(null);
  };
  const openEdit = (inst: ArrInstance) => {
    setEditingName(inst.name);
    setForm({ ...inst, api_key: '' }); // key is secret-only; left blank = keep existing
    setErr(null);
  };

  const save = async () => {
    if (!form) return;
    if (!form.name.trim() || !form.url.trim()) {
      setErr('Name and URL are required.');
      return;
    }
    const others = instances.filter((i) => i.name !== editingName);
    if (others.some((i) => i.name === form.name.trim())) {
      setErr(`A ${label.toLowerCase()} instance named "${form.name.trim()}" already exists — names must be unique within a kind.`);
      return;
    }
    const clean: ArrInstance = { ...form, name: form.name.trim(), url: form.url.trim() };
    // When editing and the key field is blank, keep the existing secret name.
    if (editingName && !clean.api_key.trim()) {
      const prev = instances.find((i) => i.name === editingName);
      clean.api_key = prev?.api_key ?? '';
    }
    const list = editingName
      ? instances.map((i) => (i.name === editingName ? clean : i))
      : [...instances, clean];
    const e = await onSaveList(list);
    if (e) {
      setErr(e);
    } else {
      setForm(null);
      setEditingName(null);
      setMsg(editingName ? 'Saved' : 'Added');
      setTimeout(() => setMsg(null), 2000);
    }
  };

  const remove = async (inst: ArrInstance) => {
    // Deleting the instance also deletes its stored secret (<kind>_<name>_api_key).
    try { await deleteSecret(`${app}_${inst.name.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'instance'}_api_key`); } catch { /* may not exist */ }
    const e = await onSaveList(instances.filter((i) => i.name !== inst.name));
    if (e) setErr(e);
  };

  return (
    <div className="service-card">
      <div className="service-head">
        <strong>{label}</strong> <HelpIcon help={helpKey} />
        <button className="btn" onClick={openAdd}>Add instance</button>
      </div>
      {instances.length === 0 && !form && (
        <div className="field-hint muted">No {label.toLowerCase()} instances configured.</div>
      )}
      {instances.map((inst) => (
        <div key={inst.name} className={`rating-row ${!inst.enabled ? 'rating-disabled' : ''}`}>
          <span className="rating-name">{inst.name}</span>
          <span className="field-hint muted">{inst.url} {!inst.enabled ? '(disabled)' : ''}</span>
          {inst.api_key && !validKey(inst.api_key) && (
            <span className="test-result err" title={`api_key "${inst.api_key}" is not a valid secret name`}>
              invalid reference — re-save instance
            </span>
          )}
          <TestButton service={`${app}:${inst.name}`} />
          {inst.enabled && <ImageWritingToggle service={`${app}:${inst.name}`} label={label} />}
          <button className="btn" onClick={() => openEdit(inst)}>Edit</button>
          <button className="btn" onClick={() => remove(inst)}>Remove</button>
        </div>
      ))}
      {form && (
        <div className="secret-field">
          <div className="field-row">
            <input className="login-input config-input"
                   placeholder={app === 'sonarr' ? 'sonarr-4k' : 'radarr-4k'}
                   value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
            <input className="login-input config-input" placeholder={app === 'sonarr' ? 'url (e.g. http://192.168.1.10:8989)' : 'url (e.g. http://192.168.1.10:7878)'}
                   value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} />
          </div>
          <div className="field-row">
            <input className="login-input config-input" type="password"
                   placeholder={editingName ? 'API key (blank = keep current)' : 'API key'}
                   value={form.api_key} onChange={(e) => setForm({ ...form, api_key: e.target.value })} />
            <input className="login-input config-input" type="number" style={{ width: 90 }}
                   title="Timeout (s)" value={String(form.timeout)}
                   onChange={(e) => setForm({ ...form, timeout: Number(e.target.value) || 30 })} />
            <label className="field-label">verify SSL
              <input type="checkbox" checked={form.verify_ssl}
                     onChange={(e) => setForm({ ...form, verify_ssl: e.target.checked })} />
            </label>
            <label className="field-label">enabled
              <input type="checkbox" checked={form.enabled}
                     onChange={(e) => setForm({ ...form, enabled: e.target.checked })} />
            </label>
          </div>
          <div className="secret-row">
            <button className="btn" onClick={save}>Save</button>
            <button className="btn" onClick={() => { setForm(null); setEditingName(null); setErr(null); }}>Cancel</button>
            <TestTyped app={app} form={form} />
          </div>
        </div>
      )}
      {err && <div className="field-msg err">{err}</div>}
      {msg && <div className="field-msg ok">{msg}</div>}
    </div>
  );
}

/** Live Sonarr/Radarr setting (read from and written to the app itself, not
 *  Finmeta's config): its metadata "images" options overwrite poster.jpg. */
function ImageWritingToggle({ service, label }: { service: string; label: string }) {
  const [on, setOn] = useState<boolean | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    getImageWriting(service).then((r) => setOn(r.enabled), (e) => setErr(e.message));
  }, [service]);
  const toggle = async (next: boolean) => {
    setBusy(true);
    setErr(null);
    try { setOn((await setImageWriting(service, next)).enabled); }
    catch (e: any) { setErr(e.message); }
    finally { setBusy(false); }
  };
  const help = `When on, ${label} saves its own poster and fan-art images into your media folders `
    + `(${label} → Settings → Metadata). They overwrite the posters Finmeta writes, so overlays `
    + `disappear after ${label}'s next refresh. Turn it off to let Finmeta manage the images. `
    + `This changes the setting in ${label} itself; ${label}'s NFO metadata is left as it is.`;
  return (
    <label className="field-label" title={err ?? undefined}>
      {label} writes images <HelpIcon help={help} />
      <input type="checkbox" checked={!!on} disabled={on === null || busy}
             onChange={(e) => toggle(e.target.checked)} />
      {err && <span className="test-result err">unavailable</span>}
    </label>
  );
}

function TestTyped({ app, form }: { app: 'sonarr' | 'radarr'; form: ArrInstance }) {
  const [result, setResult] = useState<ServiceTestResult | null>(null);
  const [busy, setBusy] = useState(false);
  const test = async () => {
    if (!form.name.trim() || !form.url.trim()) return;
    setBusy(true);
    setResult(null);
    const body: ArrTestConfigBody = {
      name: form.name.trim(), url: form.url.trim(), api_key: form.api_key.trim(),
      timeout: form.timeout, verify_ssl: form.verify_ssl,
    };
    try {
      setResult(await testArrConfig(app, body));
    } catch (e: any) {
      setResult({ ok: false, latency_ms: null, version: null, error: e.message });
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <button className="btn" onClick={test} disabled={busy || !form.url.trim()}>
        {busy ? 'Testing…' : 'Test'}
      </button>
      {result && (
        <span className={`test-result ${result.ok ? 'ok' : 'err'}`}>
          {result.ok ? `✓ ${result.version ?? 'OK'} (${result.latency_ms}ms)` : `✗ ${result.error ?? 'failed'}`}
        </span>
      )}
    </>
  );
}

const NOTIFY_EVENTS: [string, string][] = [
  ['run_failed', 'A run failed'],
  ['apply_changes', 'An apply wrote files'],
  ['webhook_items', 'The webhook processed a new title'],
  ['scan_new_findings', 'A health scan found new issues'],
];
const NOTIFY_CHANNELS: { id: string; label: string; secret: string }[] = [
  { id: 'ntfy', label: 'ntfy', secret: 'ntfy_token' },
  { id: 'discord', label: 'Discord', secret: 'discord_webhook_url' },
  { id: 'gotify', label: 'Gotify', secret: 'gotify_token' },
  { id: 'email', label: 'E-mail', secret: 'smtp_password' },
];

/** 2.4: outbound notifications. One message per run; tokens live in the Settings store. */
function NotificationsTab({ configParsed, helpFor, saveConfigPatch, secret, saveSecret, removeSecret }: {
  configParsed: any;
  helpFor: (key: string) => string | undefined;
  saveConfigPatch: (pathParts: string[], value: any) => Promise<void>;
  secret: (name: string) => SecretView | null;
  saveSecret: (name: string, value: string) => Promise<boolean>;
  removeSecret: (name: string) => Promise<void>;
}) {
  const n = configParsed.notifications ?? {};
  const [status, setStatus] = useState<Record<string, NotifyStatus>>({});
  const [testing, setTesting] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const refresh = useCallback(() => {
    getNotificationStatus().then((d) => setStatus(d.channels)).catch(() => {});
  }, []);
  useEffect(() => { refresh(); }, [refresh]);
  const save = (path: string[], v: any) =>
    void saveConfigPatch(['notifications', ...path], v).catch((e: any) => setErr(e.message));
  const runTest = (ch: string) => {
    setTesting(ch); setErr(null);
    testNotification(ch).catch((e: any) => setErr(e.message))
      .finally(() => { setTesting(null); refresh(); });
  };
  const field = (ch: string, key: string, label: string, placeholder = '', type = 'text') => (
    <ConfigField
      label={label} help={helpFor(`notifications.${ch}.${key}`)} type={type}
      value={n[ch]?.[key] ?? ''} placeholder={placeholder}
      onChange={(v) => save([ch, key], type === 'number' ? Number(v) : v)}
    />
  );
  return (
    <div className="settings-section">
      <div className="field-hint muted" style={{ marginBottom: 12 }}>
        Finmeta sends one short message per run, never one per title. A notification that fails is
        logged and never fails the run. Test sends use the saved settings, even with the channel off.
      </div>
      {err && <div className="field-msg err" style={{ marginBottom: 12 }}>{err}</div>}
      <div className="service-card">
        <div className="service-head">
          <strong>When to notify</strong> <HelpIcon help={helpFor('notifications.events')} />
        </div>
        {NOTIFY_EVENTS.map(([key, label]) => (
          <ConfigField
            key={key} label={label} type="checkbox" help={helpFor(`notifications.events.${key}`)}
            value={n.events?.[key] ?? true}
            onChange={(v) => save(['events', key], v === 'true')}
          />
        ))}
      </div>
      {NOTIFY_CHANNELS.map((c) => {
        const sec = secret(c.secret);
        const st = status[c.id];
        return (
          <div key={c.id} className="service-card">
            <div className="service-head">
              <strong>{c.label}</strong> <HelpIcon help={helpFor(`notifications.${c.id}`)} />
              <button className="btn" disabled={testing !== null} onClick={() => runTest(c.id)}>
                {testing === c.id ? 'Sending…' : 'Send test'}
              </button>
              {st && (
                <span className={`test-result ${st.ok ? 'ok' : 'err'}`}>
                  {st.ok ? '✓ last send OK' : `✗ ${st.error}`}
                </span>
              )}
            </div>
            <ConfigField
              label="Enabled" type="checkbox" help={helpFor(`notifications.${c.id}.enabled`)}
              value={n[c.id]?.enabled ?? false}
              onChange={(v) => save([c.id, 'enabled'], v === 'true')}
            />
            {c.id === 'ntfy' && field('ntfy', 'url', 'Topic URL', 'https://ntfy.sh/my-finmeta')}
            {c.id === 'gotify' && field('gotify', 'url', 'Server URL', 'http://gotify:80')}
            {c.id === 'email' && (
              <>
                {field('email', 'host', 'SMTP host', 'smtp.example.com')}
                {field('email', 'port', 'Port', '587', 'number')}
                <div className="field-row">
                  <label className="field-label">
                    Security <HelpIcon help={helpFor('notifications.email.security')} />
                  </label>
                  <select
                    className="login-input config-input" value={n.email?.security ?? 'starttls'}
                    onChange={(e) => save(['email', 'security'], e.target.value)}
                  >
                    <option value="starttls">STARTTLS (587)</option>
                    <option value="ssl">SSL (465)</option>
                    <option value="none">None</option>
                  </select>
                </div>
                {field('email', 'username', 'Username', 'empty = no login')}
                {field('email', 'from_addr', 'From', 'finmeta@example.com')}
                <ConfigField
                  label="To (comma-separated)" help={helpFor('notifications.email.to')}
                  value={(n.email?.to ?? []).join(', ')} placeholder="me@example.com"
                  onChange={(v) => save(['email', 'to'], v.split(',').map((s) => s.trim()).filter(Boolean))}
                />
              </>
            )}
            {sec && (
              <SecretField
                secret={sec}
                onSave={(v) => saveSecret(c.secret, v)}
                onDelete={() => removeSecret(c.secret)}
              />
            )}
          </div>
        );
      })}
    </div>
  );
}

interface PathMappingRow { jellyfin: string; local: string; }

function GeneralTab({ configParsed, secrets, helpFor, saveConfigPatch, resetHandler, visible }: {
  configParsed: any;
  secrets: SecretsResp | null;
  helpFor: (key: string) => string | undefined;
  saveConfigPatch: (pathParts: string[], value: any) => Promise<void>;
  resetHandler: (pathParts: string[], key: string) => (() => void) | undefined;
  visible: (key: string) => boolean;
}) {
  const [newJellyfin, setNewJellyfin] = useState('');
  const [newLocal, setNewLocal] = useState('');
  const [err, setErr] = useState<string | null>(null);
  const [detected, setDetected] = useState<PathDetectRow[] | null>(null);
  const [detecting, setDetecting] = useState(false);

  const mappings: PathMappingRow[] = configParsed?.path_mappings ?? [];
  const hasMapping = (s: PathMappingRow) =>
    mappings.some((m) => m.jellyfin === s.jellyfin && m.local === s.local);
  const runDetect = () => {
    setErr(null); setDetecting(true);
    detectPathMappings().then((d) => setDetected(d.libraries))
      .catch((e: any) => setErr(e.message)).finally(() => setDetecting(false));
  };
  const fallback: (string | null)[] = configParsed?.artwork_language_fallback ?? [null];

  const patchMappings = (rows: PathMappingRow[]) => {
    setErr(null);
    void saveConfigPatch(['path_mappings'], rows).catch((e: any) => setErr(e.message));
  };

  const addMapping = () => {
    if (!newJellyfin.trim() || !newLocal.trim()) return;
    patchMappings([...mappings, { jellyfin: newJellyfin.trim(), local: newLocal.trim() }]);
    setNewJellyfin('');
    setNewLocal('');
  };

  const setFallbackAt = (idx: number, value: string) => {
    const next = fallback.slice();
    next[idx] = value === '' ? null : value;
    void saveConfigPatch(['artwork_language_fallback'], next).catch(() => {});
  };

  // S9d2-fix2 step 5c: a field whose value comes from an env var (e.g. the
  // server key via server.api_key_env) is shown locked with the env var name.
  // One stored key per server type (2.4): jellyfin_api_key / emby_api_key / silo_api_key.
  const jellyfinKey = secrets?.secrets[`${configParsed?.server?.type ?? 'jellyfin'}_api_key`] ?? null;
  const server = serverName(configParsed);

  const rDryRun = resetHandler(['dry_run'], 'dry_run');
  const rLanguage = resetHandler(['language'], 'language');
  const rArtPreset = resetHandler(['artwork_selection', 'preset'], 'artwork_selection.preset');
  const rArtTopN = resetHandler(['artwork_selection', 'top_n'], 'artwork_selection.top_n');
  const rBackupRetention = resetHandler(['backup_retention_days'], 'backup_retention_days');
  const rRecentDays = resetHandler(['status_overlay', 'recent_days'], 'status_overlay.recent_days');
  const rDateStyle = resetHandler(['status_overlay', 'date_style'], 'status_overlay.date_style');
  const rCreateCollections = resetHandler(['status_overlay', 'create_collections'], 'status_overlay.create_collections');

  return (
    <div className="settings-section">
      <h3>General</h3>
      {visible('dry_run') && (
      <div className="field-row">
        <label className="field-label">
          dry_run <HelpIcon help={helpFor('dry_run')} />
          {rDryRun && <ResetButton onClick={rDryRun} />}
        </label>
        <input
          type="checkbox"
          checked={Boolean(configParsed?.dry_run)}
          onChange={(e) => void saveConfigPatch(['dry_run'], e.target.checked).catch(() => {})}
        />
      </div>
      )}
      {visible('language') && (
      <ConfigField
        label="language"
        help={helpFor('language')}
        value={configParsed?.language ?? ''}
        placeholder="en-US"
        onChange={(v) => void saveConfigPatch(['language'], v).catch(() => {})}
        onReset={rLanguage}
      />
      )}
      {/* S9d4a: global artwork selection preset + top_n */}
      {visible('artwork_selection.preset') && (
      <div className="field-row">
        <label className="field-label">
          artwork_selection.preset <HelpIcon help={helpFor('artwork_selection.preset')} />
          {rArtPreset && <ResetButton onClick={rArtPreset} />}
        </label>
        <select
          className="login-input config-input"
          value={configParsed?.artwork_selection?.preset ?? 'best_rated'}
          onChange={(e) => void saveConfigPatch(['artwork_selection', 'preset'], e.target.value).catch(() => {})}
        >
          <option value="best_rated">best_rated</option>
          <option value="random_top_n">random_top_n</option>
        </select>
      </div>
      )}
      {visible('artwork_selection.top_n') && (
      <ConfigField
        label="artwork_selection.top_n"
        help={helpFor('artwork_selection.top_n')}
        type="number" min={1} max={20}
        value={configParsed?.artwork_selection?.top_n ?? 3}
        onChange={(v) => void saveConfigPatch(['artwork_selection', 'top_n'], Math.max(1, Number(v) || 1)).catch(() => {})}
        onReset={rArtTopN}
      />
      )}
      {/* 2026-10-26: jellyfin_api removed (Jellyfin kept re-asserting a local
          poster/backdrop/logo file over an API-uploaded one) -- sidecar is
          now the only write method, so there's nothing left to choose here. */}
      {visible('artwork_write_method') && (
      <div className="field-row">
        <label className="field-label">
          artwork_write_method <HelpIcon help={helpFor('artwork_write_method')} />
        </label>
        <input className="login-input config-input" value="sidecar" disabled readOnly />
      </div>
      )}
      {/* S9d5: backup trash retention (days a superseded backup is kept before deletion) */}
      {visible('backup_retention_days') && (
      <ConfigField
        label="backup_retention_days"
        help={helpFor('backup_retention_days')}
        type="number" min={0} max={365}
        value={configParsed?.backup_retention_days ?? 14}
        onChange={(v) => void saveConfigPatch(['backup_retention_days'], Math.max(0, Number(v) || 0)).catch(() => {})}
        onReset={rBackupRetention}
      />
      )}
      {/* 2026-10-26 operator request: Sonarr/Radarr-style log download --
          deliberately a one-shot file, not a live browsable/searchable
          view, to avoid adding an always-on cost for something used rarely. */}
      <div className="field-row">
        <label className="field-label">Download log</label>
        <a className="btn" href="/api/logs/export">Download log</a>
      </div>
      {/* S9g1/K7a: TV show status (Sonarr) — recent-days window + optional per-status collections */}
      {visible('status_overlay.recent_days') && (
      <ConfigField
        label="status_overlay.recent_days"
        help={helpFor('status_overlay.recent_days')}
        type="number" min={0} max={90}
        value={configParsed?.status_overlay?.recent_days ?? 14}
        onChange={(v) => void saveConfigPatch(['status_overlay', 'recent_days'], Math.max(0, Number(v) || 0)).catch(() => {})}
        onReset={rRecentDays}
      />
      )}
      {/* 2026-10-26 operator request: pick between the relative wording
          (TODAY/TOMORROW/weekday) and the plain DD.MM date it replaced. */}
      {visible('status_overlay.date_style') && (
      <div className="field-row">
        <label className="field-label">
          status_overlay.date_style <HelpIcon help={helpFor('status_overlay.date_style')} />
          {rDateStyle && <ResetButton onClick={rDateStyle} />}
        </label>
        <select
          className="login-input config-input"
          value={configParsed?.status_overlay?.date_style ?? 'relative'}
          onChange={(e) => void saveConfigPatch(['status_overlay', 'date_style'], e.target.value).catch(() => {})}
        >
          <option value="relative">relative (TODAY / TOMORROW / weekday / DD.MM)</option>
          <option value="classic">classic (always DD.MM)</option>
          <option value="weekday">weekday (always a day name, never a date)</option>
        </select>
      </div>
      )}
      {visible('status_overlay.create_collections') && (
      <div className="field-row">
        <label className="field-label">
          status_overlay.create_collections <HelpIcon help={helpFor('status_overlay.create_collections')} />
          {rCreateCollections && <ResetButton onClick={rCreateCollections} />}
        </label>
        <input
          type="checkbox"
          checked={Boolean(configParsed?.status_overlay?.create_collections)}
          onChange={(e) => void saveConfigPatch(['status_overlay', 'create_collections'], e.target.checked).catch(() => {})}
        />
      </div>
      )}
      {visible('artwork_language_fallback') && (
      <div className="field-row">
        <label className="field-label">
          artwork_language_fallback <HelpIcon help={helpFor('artwork_language_fallback')} />
        </label>
        <div className="ordered-list">
          {fallback.map((lang, idx) => (
            <div key={idx} className="ordered-row">
              <span className="rating-order">{idx + 1}</span>
              <input
                className="login-input config-input"
                type="text"
                value={lang ?? ''}
                placeholder="(textless)"
                onChange={(e) => setFallbackAt(idx, e.target.value)}
              />
              <button
                className="btn rating-arrow"
                disabled={idx === 0}
                onClick={() => {
                  const next = fallback.slice();
                  [next[idx - 1], next[idx]] = [next[idx], next[idx - 1]];
                  void saveConfigPatch(['artwork_language_fallback'], next).catch(() => {});
                }}
              >↑</button>
              <button
                className="btn rating-arrow"
                disabled={idx === fallback.length - 1}
                onClick={() => {
                  const next = fallback.slice();
                  [next[idx + 1], next[idx]] = [next[idx], next[idx + 1]];
                  void saveConfigPatch(['artwork_language_fallback'], next).catch(() => {});
                }}
              >↓</button>
              <button
                className="btn rating-arrow"
                disabled={fallback.length <= 1}
                onClick={() => {
                  const next = fallback.slice();
                  next.splice(idx, 1);
                  void saveConfigPatch(['artwork_language_fallback'], next).catch(() => {});
                }}
              >✕</button>
            </div>
          ))}
        </div>
      </div>
      )}
      <div className="field-row">
        <label className="field-label">
          path_mappings <HelpIcon help={helpFor('path_mappings')} />
        </label>
        <table className="mapping-table">
          <thead>
            <tr><th>{server} path</th><th>Local path</th><th /></tr>
          </thead>
          <tbody>
            {mappings.map((m, idx) => (
              <tr key={idx}>
                <td>{m.jellyfin}</td>
                <td>{m.local}</td>
                <td>
                  <button className="btn rating-arrow" onClick={() => {
                    const next = mappings.slice();
                    next.splice(idx, 1);
                    patchMappings(next);
                  }}>✕</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="mapping-add">
          <input
            className="login-input config-input"
            type="text"
            value={newJellyfin}
            placeholder={`/media (${server})`}
            onChange={(e) => setNewJellyfin(e.target.value)}
          />
          <input
            className="login-input config-input"
            type="text"
            value={newLocal}
            placeholder="/media (local)"
            onChange={(e) => setNewLocal(e.target.value)}
          />
          <button className="btn" onClick={addMapping}>Add</button>
          <button className="btn" onClick={runDetect} disabled={detecting}
            title={`Find where Finmeta sees each ${server} library's files and suggest mappings`}>
            {detecting ? 'Detecting…' : 'Detect'}
          </button>
        </div>
        {detected && (
          <table className="mapping-table">
            <thead>
              <tr><th>Library</th><th>Result</th><th /></tr>
            </thead>
            <tbody>
              {detected.length === 0 && (
                <tr><td colSpan={3} className="muted">{server} reported no libraries.</td></tr>
              )}
              {detected.map((r) => (
                <tr key={r.library}>
                  <td>{r.library}</td>
                  <td>
                    {r.status === 'mapped' && 'Already mapped: Finmeta finds its files.'}
                    {r.status === 'found' && r.suggestion && (
                      <>
                        <code>{r.suggestion.jellyfin}</code> → <code>{r.suggestion.local}</code>
                        {!r.size_checked && <span className="muted"> (file size not checked)</span>}
                      </>
                    )}
                    {r.status === 'not_found' && (
                      <span className="muted">
                        Not found under Finmeta's mounts. Mount the share into Finmeta's container, or add the mapping by hand.
                      </span>
                    )}
                    {r.status === 'no_items' && <span className="muted">No movie or episode file to test with.</span>}
                    {r.status === 'error' && <span className="muted">Could not read this library from {server}.</span>}
                    {r.server_path && <div className="muted field-hint">{server} sees: <code>{r.server_path}</code></div>}
                  </td>
                  <td>
                    {r.status === 'found' && r.suggestion && (
                      hasMapping(r.suggestion)
                        ? <span className="muted">Added</span>
                        : <button className="btn" onClick={() => patchMappings([...mappings, r.suggestion!])}>Add</button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
      {jellyfinKey?.locked && (
        <div className="muted field-hint">
          {server} API key: set by environment variable <code>{jellyfinKey.env_var}</code>
        </div>
      )}
      {err && <div className="field-msg err">{err}</div>}
      {secrets && !secrets.encrypted_at_rest && (
        <div className="warn-banner">
          ⚠ Secrets are stored in plaintext. Set <code>FINMETA_SECRET_KEY</code> to enable encryption at rest.
        </div>
      )}
    </div>
  );
}

// 'overlays' joined this list 2026-11-09 once the modern Overlay Studio
// page reached parity (base settings/per-element fine-tuning/format rules/
// named styles) -- see OverlaysPage.tsx's header comment for the full
// history of what that took.
const REDUNDANT_TABS: Tab[] = ['libraries', 'schedules', 'trending', 'collections', 'overlays'];

export default function SettingsPage({ onBack, initialTab, initialOverlayLibrary, hideRedundantTabs }: Props) {
  const [tab, setTab] = useState<Tab>(initialTab ?? 'general');
  const visibleTabs = hideRedundantTabs ? TABS.filter((t) => !REDUNDANT_TABS.includes(t.id)) : TABS;
  // S9d2-fix2 step 1: remount OverlaysEditor when the deep link changes.
  const [overlayKey, setOverlayKey] = useState(0);
  // S9d2-fix2 step 1 (+ S9d4c step 4: also set from PreviewPane's "Edit
  // overlay profile" link): library preselected via a deep link.
  const [overlayLib, setOverlayLib] = useState<string | null>(initialOverlayLibrary ?? null);


  const [secrets, setSecrets] = useState<SecretsResp | null>(null);
  const [help, setHelp] = useState<HelpResp | null>(null);
  const [configYaml, setConfigYaml] = useState('');
  const [configMsg, setConfigMsg] = useState<string | null>(null);
  const [configErr, setConfigErr] = useState<string | null>(null);
  const [secretErr, setSecretErr] = useState<string | null>(null);

  const [providers, setProviders] = useState<Provider[]>([]);
  const [configParsed, setConfigParsed] = useState<any>(null);
  // What the configured media server can do (GET /api/config); null = not known yet, show all.
  const [serverCaps, setServerCaps] = useState<string[] | null>(null);
  const [siloPending, setSiloPending] = useState(false);
  const [ratingSources, setRatingSources] = useState<RatingSourcesResp | null>(null);

  // SPEC_S13.md S13b item 2: "on, but its prerequisite is missing" warnings,
  // computed server-side (api/config_warnings.py) and refreshed after saves.
  const [warnings, setWarnings] = useState<{ path: string; message: string }[]>([]);
  const refreshWarnings = useCallback(() => {
    getConfig().then((d) => setWarnings(d.warnings ?? [])).catch(() => {});
  }, []);

  const load = useCallback(() => {
    getSecrets().then(setSecrets).catch(() => {});
    getHelp().then(setHelp).catch(() => {});
    getConfig().then((d) => {
      setConfigYaml(d.yaml); setConfigParsed(d.parsed); setWarnings(d.warnings ?? []);
      setServerCaps(d.server_capabilities ?? null);
    }).catch(() => {});
    getProviders().then((d) => setProviders(d.providers)).catch(() => {});
    getRatingSources().then(setRatingSources).catch(() => {});
  }, []);

  useEffect(() => { load(); }, [load]);

  const saveSecret = async (name: string, value: string): Promise<boolean> => {
    try {
      await putSecret(name, value);
      load();
      return true;
    } catch (e: any) {
      setSecretErr(e.message ?? 'Save failed');
      return false;
    }
  };

  const removeSecret = async (name: string) => {
    setSecretErr(null);
    try {
      await deleteSecret(name);
      load();
    } catch (e: any) {
      setSecretErr(e.message ?? 'Clear failed');
    }
  };

  const saveConfig = async () => {
    setConfigMsg(null);
    setConfigErr(null);
    try {
      await putConfig(configYaml);
      setConfigMsg('Config saved');
      setConfigParsed(YAML.load(configYaml));
      setPendingDiff(null);
      refreshWarnings();
      setTimeout(() => setConfigMsg(null), 3000);
    } catch (e: any) {
      setConfigErr(e.message);
    }
  };

  // SPEC_S13.md S13b item 4: review the diff before committing a raw-YAML
  // edit. configParsed is always the last value this page actually wrote
  // (every ConfigField/saveConfigPatch path updates it too), so it's the
  // correct "before" even when the diff is triggered from a hand-edited
  // textarea that has drifted from whatever tab was open last.
  const [pendingDiff, setPendingDiff] = useState<ConfigDiffEntry[] | null>(null);
  const reviewConfigSave = () => {
    setConfigErr(null);
    let parsed: unknown;
    try {
      parsed = YAML.load(configYaml);
    } catch (e: any) {
      setConfigErr(`Invalid YAML: ${e.message}`);
      return;
    }
    const diff = diffConfigs(configParsed, parsed);
    if (diff.length === 0) { setConfigMsg('No changes to save.'); setTimeout(() => setConfigMsg(null), 2000); return; }
    setPendingDiff(diff);
  };

  // Edit one config field by dotted path; re-serializes the parsed object to
  // YAML and saves through the existing PUT /api/config hot-reload path.
  const saveConfigPatch = async (pathParts: string[], value: any) => {
    if (!configParsed) return;
    const updated = patchParsed(configParsed, pathParts, value);
    try {
      const yamlText = YAML.dump(updated, { noRefs: true });
      await putConfig(yamlText);
      setConfigYaml(yamlText);
      setConfigParsed(updated);
      refreshWarnings();
    } catch (e: any) {
      throw e; // caller decides how to surface the error
    }
  };

  const srvName = siloPending ? 'Silo' : serverName(configParsed);
  const secret = (name: string): SecretView | null => secrets?.secrets[name] ?? null;
  const helpFor = (key: string): string | undefined =>
    help?.help[key]?.long;

  // SPEC_S13.md S13b item 3: undefined when the field has no Pydantic
  // default (a required field) -- callers pass this straight to ConfigField/
  // ResetButton's onReset prop, so a required field just gets no button.
  const resetHandler = (pathParts: string[], key: string): (() => void) | undefined => {
    const h = help?.help[key];
    if (!h?.has_default) return undefined;
    return () => { void saveConfigPatch(pathParts, h.default ?? null).catch(() => {}); };
  };

  // SPEC_S13.md S13b item 6: Basic/Advanced/Expert, a filter over fields
  // that have been hand-tagged with a tier (most of the 159 haven't yet --
  // a field with no tier recorded always shows, at every level, so an
  // unclassified setting is never accidentally hidden). Persisted locally;
  // each level shows its own tier plus everything simpler.
  const [level, setLevel] = useState<'basic' | 'advanced' | 'expert'>(() => {
    try { return (localStorage.getItem('finmeta-settings-level') as any) || 'basic'; } catch { return 'basic'; }
  });
  useEffect(() => { try { localStorage.setItem('finmeta-settings-level', level); } catch { /* ignore */ } }, [level]);
  const TIER_RANK: Record<string, number> = { basic: 0, advanced: 1, expert: 2 };
  const visible = (key: string): boolean => {
    const tier = help?.help[key]?.tier;
    if (!tier) return true;
    return TIER_RANK[tier] <= TIER_RANK[level];
  };

  // SPEC_S13.md S13b item 1: cross-category search, client-side over the
  // already-loaded help index -- 159 entries is nothing to filter in-browser.
  const [search, setSearch] = useState('');
  const searchResults = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (q.length < 2 || !help) return [];
    return Object.entries(help.help)
      .filter(([key]) => {
        const seg = key.split('.')[0];
        return !SEARCH_EXCLUDED_PREFIXES.has(seg);
      })
      .filter(([key, h]) =>
        key.toLowerCase().includes(q) || h.short.toLowerCase().includes(q) || h.long.toLowerCase().includes(q))
      .slice(0, 20)
      .map(([key, h]) => ({ key, short: h.short, tab: tabForHelpKey(key) }));
  }, [search, help]);

  return (
    <div className="settings-page">
      <header className="settings-header">
        <button className="btn settings-back" onClick={onBack}>← Back</button>
        <h2>Settings</h2>
        <div className="settings-actions">
          <button className="btn" onClick={() => { logout().then(onBack); }}>Log out</button>
        </div>
      </header>

      <div className="settings-search">
        <div className="settings-level">
          {(['basic', 'advanced', 'expert'] as const).map((lv) => (
            <button
              key={lv}
              type="button"
              className={`settings-level-btn ${lv === level ? 'active' : ''}`}
              onClick={() => setLevel(lv)}
            >
              {lv === 'basic' ? 'Basic' : lv === 'advanced' ? 'Advanced' : 'Expert'}
            </button>
          ))}
        </div>
        <input
          className="login-input config-input"
          type="search"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Search all settings…"
        />
        {search.trim().length >= 2 && (
          <div className="settings-search-results">
            {searchResults.length === 0 ? (
              <div className="field-hint muted settings-search-empty">No matches for "{search}".</div>
            ) : (
              searchResults.map((r) => (
                <button
                  key={r.key}
                  type="button"
                  className="settings-search-result"
                  onClick={() => {
                    // A hidden (redundant) tab has no nav button to land on --
                    // send the search there to the page that now owns it
                    // instead (Automation covers schedules/trending/
                    // collections, Profiles covers libraries); Advanced's
                    // raw YAML still reaches the field either way.
                    if (hideRedundantTabs && REDUNDANT_TABS.includes(r.tab)) setTab('advanced');
                    else setTab(r.tab);
                    setSearch('');
                  }}
                >
                  <span className="settings-search-result-key">{r.key}</span>
                  <span className="settings-search-result-short">{r.short}</span>
                  <span className="settings-search-result-tab">
                    {TABS.find((t) => t.id === (hideRedundantTabs && REDUNDANT_TABS.includes(r.tab) ? 'advanced' : r.tab))?.label}
                  </span>
                </button>
              ))
            )}
          </div>
        )}
      </div>

      {warnings.length > 0 && (
        <div className="settings-warnings" role="status">
          <strong>{warnings.length} setting{warnings.length === 1 ? '' : 's'} won't take effect:</strong>
          <ul>
            {warnings.map((w, i) => (
              <li key={i}>
                <button type="button" className="btn btn-ghost settings-warning-path"
                        title="Find this setting"
                        onClick={() => setSearch(w.path.replace(/\[\d+\].*$/, ''))}>
                  {w.path}
                </button>{' '}
                {w.message}
              </li>
            ))}
          </ul>
        </div>
      )}

      <nav className="settings-tabs">
        {visibleTabs.map((t) => (
          <button
            key={t.id}
            className={`settings-tab ${t.id === tab ? 'active' : ''}`}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </nav>

      <div className="settings-body">
        {tab === 'general' && configParsed && (
          <GeneralTab
            configParsed={configParsed}
            secrets={secrets}
            helpFor={helpFor}
            saveConfigPatch={saveConfigPatch}
            resetHandler={resetHandler}
            visible={visible}
          />
        )}

        {tab === 'local' && (
          <div className="settings-section">
            <h3>Local services</h3>
            {providers.filter((p) => p.kind === 'local').map((p) => (
              <div key={p.name} className="service-card">
                <div className="service-head">
                  <strong>{p.name === 'jellyfin' ? 'Media server' : p.label}</strong> <HelpIcon help={p.long} />
                  <TestButton service={p.name} />
                </div>
                {p.requires_key && p.secret && secret(p.secret)
                  // Silo not saved yet: the key would land on the old type's name
                  && !(siloPending && p.name === 'jellyfin') && (
                  <SecretField
                    secret={secret(p.secret)!}
                    onSave={(v) => saveSecret(p.secret!, v)}
                    onDelete={() => removeSecret(p.secret!)}
                  />
                )}
                {/* Local assets: show the configured asset dir + status */}
                {p.name === 'local' && configParsed && (
                  <div className="field-row">
                    <ConfigField
                      label="Asset directory"
                      help={helpFor('sources.local.path')}
                      value={configParsed.sources?.local?.path ?? ''}
                      onChange={(v) => void saveConfigPatch(['sources','local','path'], v).catch(() => {})}
                      onReset={resetHandler(['sources','local','path'], 'sources.local.path')}
                    />
                    <span className={`test-result ${configParsed.sources?.local?.enabled ? 'ok' : 'err'}`} style={{ alignSelf: 'center' }}>
                      {configParsed.sources?.local?.enabled ? '✓ enabled' : '✗ disabled (sources.local.enabled)'}
                    </span>
                  </div>
                )}
                {/* Jellyfin connection fields (S9b3 step 1) */}
                {p.name === 'jellyfin' && configParsed && (
                  <>
                    <div className="field-row">
                      <label className="field-label">
                        Server type <HelpIcon help={helpFor('server.type')} />
                      </label>
                      <select
                        className="login-input config-input"
                        value={siloPending ? 'silo' : (configParsed.server?.type ?? 'jellyfin')}
                        onChange={(e) => {
                          const t = e.target.value;
                          // Silo is refused without its web URL: ask for it first, save both together.
                          if (t === 'silo' && !configParsed.server?.silo_api_url) { setSiloPending(true); return; }
                          setSiloPending(false);
                          void saveConfigPatch(['server','type'], t).then(() => { load(); void refreshServerInfo(); }).catch(() => {});
                        }}
                      >
                        <option value="jellyfin">Jellyfin</option>
                        <option value="emby">Emby</option>
                        <option value="silo">Silo</option>
                      </select>
                    </div>
                    <ConfigField
                      label={srvName === 'Silo' ? 'Jellyfin-compatible URL' : 'URL'}
                      help={helpFor('server.url')}
                      value={configParsed.server?.url ?? ''}
                      placeholder={srvName === 'Silo' ? "http://silo-host:8096 (Silo's Jellyfin port)"
                        : srvName === 'Emby' ? 'http://emby-host:8096' : 'http://jellyfin-host:8096'}
                      onChange={(v) => void saveConfigPatch(['server','url'], v).catch(() => {})}
                      onReset={resetHandler(['server','url'], 'server.url')}
                    />
                    {(siloPending || configParsed.server?.type === 'silo') && (
                    <ConfigField
                      label="Silo web URL"
                      help={helpFor('server.silo_api_url')}
                      value={configParsed.server?.silo_api_url ?? ''}
                      placeholder="http://silo-host:8080 (Silo's web port, needed for Silo)"
                      onChange={(v) => {
                        if (!siloPending) { void saveConfigPatch(['server','silo_api_url'], v).catch(() => {}); return; }
                        void saveConfigPatch(['server'], { ...configParsed.server, type: 'silo', silo_api_url: v })
                          .then(() => { setSiloPending(false); load(); void refreshServerInfo(); }).catch(() => {});
                      }}
                    />
                    )}
                    {visible('server.base_path') && (
                    <ConfigField
                      label="Base path"
                      help={helpFor('server.base_path')}
                      value={configParsed.server?.base_path ?? ''}
                      placeholder={`/${srvName.toLowerCase()} (optional)`}
                      onChange={(v) => void saveConfigPatch(['server','base_path'], v || null).catch(() => {})}
                      onReset={resetHandler(['server','base_path'], 'server.base_path')}
                    />
                    )}
                    {visible('server.verify_ssl') && (
                    <ConfigField
                      label="Verify SSL"
                      help={helpFor('server.verify_ssl')}
                      type="checkbox"
                      value={configParsed.server?.verify_ssl ?? true}
                      onChange={(v) => void saveConfigPatch(['server','verify_ssl'], v === 'true').catch(() => {})}
                      onReset={resetHandler(['server','verify_ssl'], 'server.verify_ssl')}
                    />
                    )}
                    {visible('server.timeout') && (
                    <ConfigField
                      label="Timeout (s)"
                      help={helpFor('server.timeout')}
                      type="number"
                      value={configParsed.server?.timeout ?? 30}
                      onChange={(v) => void saveConfigPatch(['server','timeout'], Number(v)).catch(() => {})}
                      onReset={resetHandler(['server','timeout'], 'server.timeout')}
                    />
                    )}
                    <WebhookSection server={srvName} />
                  </>
                )}
                {p.rate_limit && (
                  <div className="field-hint muted">{p.rate_limit}</div>
                )}
                {p.coming_later && (
                  <div className="field-hint muted">Coming later</div>
                )}
              </div>
            ))}
            {/* Sonarr / Radarr instances (S9f1a-fix) */}
            {(['sonarr', 'radarr'] as const).map((app) => (
              <MediaAppInstances
                key={app}
                app={app}
                label={app === 'sonarr' ? 'Sonarr' : 'Radarr'}
                helpKey={helpFor(`media_apps.${app}`)}
                instances={(configParsed?.media_apps?.[app] ?? []) as ArrInstance[]}
                validKey={(name: string) => {
                  const inst = (configParsed?.media_apps?.[app] ?? []).find((i: any) => i.api_key === name);
                  if (inst && typeof inst.api_key_valid === 'boolean') return inst.api_key_valid;
                  return Boolean(secrets?.secrets[name]);
                }}
                onSaveList={async (list) => {
                  try {
                    // S9d2-fix2 step A: the form's api_key is a literal KEY value.
                    // Store it in the secrets store under <kind>_<name>_api_key and
                    // write only that NAME into the config — never the key itself.
                    const stored: typeof list = [];
                    for (const inst of list) {
                      const keyVal = (inst.api_key ?? '').trim();
                      if (!keyVal) { stored.push(inst); continue; } // blank = keep existing secret name
                      const slug = inst.name.toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'instance';
                      const secretName = `${app}_${slug}_api_key`;
                      await putSecret(secretName, keyVal);
                      stored.push({ ...inst, api_key: secretName });
                    }
                    await saveConfigPatch(['media_apps', app], stored);
                    return null;
                  } catch (e: any) {
                    return e.message ?? 'Save failed';
                  }
                }}
              />
            ))}
          </div>
        )}

        {tab === 'external' && (
          <div className="settings-section">
            <h3>External services</h3>
            {providers.filter((p) => p.kind === 'external').map((p) => (
              <div key={p.name} className={`service-card ${!p.enabled ? 'service-disabled' : ''}`}>
                <div className="service-head">
                  <strong>{p.label}</strong> <HelpIcon help={p.long} />
                  <TestButton service={p.name} />
                </div>
                {/* Enabled toggle (S9b3 step 2). TMDb excluded: it is the
                    zero-config default source and other code paths assume
                    it is always available (SPEC §C). */}
                {configParsed && ['mdblist', 'imdb_datasets', 'fanart', 'omdb'].includes(p.name) && (
                  <ConfigField
                    label="Enabled"
                    help={helpFor(`sources.${p.name}.enabled`)}
                    type="checkbox"
                    value={configParsed.sources?.[p.name]?.enabled ?? false}
                    onChange={(v) => void saveConfigPatch(['sources', p.name, 'enabled'], v === 'true').catch(() => {})}
                    onReset={resetHandler(['sources', p.name, 'enabled'], `sources.${p.name}.enabled`)}
                  />
                )}
                {p.requires_key && p.secret && secret(p.secret) && (
                  <SecretField
                    secret={secret(p.secret)!}
                    onSave={(v) => saveSecret(p.secret!, v)}
                    onDelete={() => removeSecret(p.secret!)}
                  />
                )}
                {p.get_key_url && (
                  <div className="field-hint muted">
                    <a href={p.get_key_url} target="_blank" rel="noreferrer" className="link">
                      Get a {p.label} API key
                    </a>
                  </div>
                )}
                {p.rate_limit && (
                  <div className="field-hint muted">{p.rate_limit}</div>
                )}
                {p.coming_later && (
                  <div className="field-hint muted">Coming later</div>
                )}
              </div>
            ))}
          </div>
        )}

        {tab === 'secrets' && (
          <div className="settings-section">
            <h3>Secrets</h3>
            <div className="field-hint muted" style={{ marginBottom: 12 }}>
              API keys are stored encrypted at rest in the Settings store. A value set via its
              environment variable takes precedence and locks the field here. Values are never
              shown back — only a masked hint.
            </div>
            {secretErr && <div className="field-msg err" style={{ marginBottom: 12 }}>{secretErr}</div>}
            {!secrets && <div className="field-hint muted">Loading…</div>}
            {secrets && Object.values(secrets.secrets).map((sec) => (
              <div key={sec.name} className="service-card secret-row-card">
                <div className="service-head">
                  <strong>{sec.short}</strong> <HelpIcon help={sec.help} />
                  <span className={`test-result ${sec.configured ? 'ok' : 'err'}`}>
                    {sec.configured ? '✓ configured' : '✗ not set'}
                  </span>
                </div>
                <div className="field-hint muted">
                  name: <code>{sec.name}</code> · source:{' '}
                  {sec.source === 'env' ? `environment variable ${sec.env_var}`
                    : sec.source === 'ui' ? 'Settings store' : 'none'}
                </div>
                <SecretField
                  secret={sec}
                  onSave={(v) => saveSecret(sec.name, v)}
                  onDelete={() => removeSecret(sec.name)}
                />
              </div>
            ))}
          </div>
        )}

        {tab === 'ratings' && (
          <div className="settings-section">
            <h3>Rating sources</h3>
            <div className="field-hint muted" style={{ marginBottom: 12 }}>
              For each rating field, providers are tried in order; the first one with a value wins.
              Reorder with the arrows. Disabled or unconfigured providers are greyed out.
              Scales: IMDb/TMDb/Trakt 0–10 · Rotten Tomatoes/Metacritic 0–100 · Letterboxd 0–5.
            </div>
            {ratingSources?.fields.map((f) => (
              <div key={f.name} className="service-card">
                <div className="service-head">
                  <strong>{f.label}</strong>
                  <HelpIcon help={`Canonical scale for ${f.label}: see field help.`} />
                </div>
                {f.providers.length === 0 && (
                  <div className="field-hint muted">No providers configured for this field.</div>
                )}
                {f.providers.map((prov, idx) => {
                  const enabled = ratingSources?.enabled_by_name[prov] ?? false;
                  return (
                    <div key={prov} className={`rating-row ${!enabled ? 'rating-disabled' : ''}`}>
                      <span className="rating-order">{idx + 1}</span>
                      <span className="rating-name">{prov}</span>
                      {!enabled && <span className="rating-hint">disabled / unconfigured</span>}
                      <span className="rating-arrows">
                        <button
                          className="btn rating-arrow"
                          disabled={idx === 0}
                          onClick={() => {
                            const arr = [...f.providers];
                            [arr[idx - 1], arr[idx]] = [arr[idx], arr[idx - 1]];
                            saveConfigPatch(['sources', 'field_sources', f.name], arr);
                          }}
                        >↑</button>
                        <button
                          className="btn rating-arrow"
                          disabled={idx === f.providers.length - 1}
                          onClick={() => {
                            const arr = [...f.providers];
                            [arr[idx + 1], arr[idx]] = [arr[idx], arr[idx + 1]];
                            saveConfigPatch(['sources', 'field_sources', f.name], arr);
                          }}
                        >↓</button>
                      </span>
                    </div>
                  );
                })}
              </div>
            ))}
          </div>
        )}

        {tab === 'overlays' && (
          <div key={overlayKey}><OverlaysEditor initialLibrary={overlayLib} /></div>
        )}

        {tab === 'libraries' && <ProfilesPanel onEditInOverlays={(lib) => {
          // S9d2-fix2 step 1: open the Overlays tab with this library selected.
          setOverlayLib(lib);
          setTab('overlays');
          setOverlayKey((k) => k + 1);
        }} />}

        {tab === 'schedules' && <SchedulesPanel />}

        {tab === 'trending' && <TrendingPanel />}
        {tab === 'collections' && (serverCaps && !serverCaps.includes('collections')
          ? <div className="settings-section muted">Your media server does not support collections (yet).</div>
          : <CollectionsPanel />)}

        {tab === 'notifications' && configParsed && (
          <NotificationsTab
            configParsed={configParsed} helpFor={helpFor} saveConfigPatch={saveConfigPatch}
            secret={secret} saveSecret={saveSecret} removeSecret={removeSecret}
          />
        )}

        {tab === 'advanced' && (
          <div className="settings-section">
            <h3>Advanced — raw YAML</h3>
            <textarea
              className="yaml-editor"
              value={configYaml}
              onChange={(e) => setConfigYaml(e.target.value)}
              rows={24}
              spellCheck={false}
            />
            <div className="yaml-actions">
              <button className="btn primary" onClick={reviewConfigSave}>Save config</button>
              {configMsg && <span className="field-msg ok">{configMsg}</span>}
              {configErr && <span className="field-msg err">{configErr}</span>}
            </div>
            {pendingDiff && (
              <div className="config-diff-review">
                <h4>Review before saving — {pendingDiff.length} field{pendingDiff.length === 1 ? '' : 's'} changed</h4>
                <div className="config-diff-list">
                  {pendingDiff.map((d) => (
                    <div key={d.path} className={`config-diff-row config-diff-${d.change}`}>
                      <span className="config-diff-path">{d.path}</span>
                      {d.change === 'add' && <span className="config-diff-val">+ {diffValueText(d.after)}</span>}
                      {d.change === 'remove' && <span className="config-diff-val">− {diffValueText(d.before)}</span>}
                      {d.change === 'update' && (
                        <span className="config-diff-val">{diffValueText(d.before)} → {diffValueText(d.after)}</span>
                      )}
                    </div>
                  ))}
                </div>
                <div className="yaml-actions">
                  <button className="btn primary" onClick={saveConfig}>Confirm save</button>
                  <button className="btn btn-ghost" onClick={() => setPendingDiff(null)}>Cancel</button>
                </div>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
