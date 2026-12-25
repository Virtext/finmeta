import React, { useEffect, useState } from 'react';
import { addServer, getServers, removeServer, renameServer, type ServerRow } from '../api';
import { Badge, Button, Card, CardHeader, ErrorState, Input, Select, Skeleton, useToast } from '../ui';

// 3.0: every server has its own settings, history and address (/s/<id>/).
const TYPES = [{ value: 'jellyfin', label: 'Jellyfin' }, { value: 'emby', label: 'Emby' }, { value: 'silo', label: 'Silo' }];
const EMPTY = { name: '', type: 'jellyfin', url: '', api_key: '', silo_api_url: '' };

export function ServersPage(): React.ReactElement {
  const toast = useToast();
  const [rows, setRows] = useState<ServerRow[] | null>(null);
  const [current, setCurrent] = useState('main');
  const [err, setErr] = useState<string | null>(null);
  const [draft, setDraft] = useState(EMPTY);
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(null);
  const [removing, setRemoving] = useState<string | null>(null);

  const load = () => getServers().then((r) => { setRows(r.servers); setCurrent(r.current); }).catch((e) => setErr((e as Error).message));
  useEffect(() => { void load(); }, []);

  async function run(work: () => Promise<void>) {
    setBusy(true);
    try { await work(); } catch (e) { toast.push({ message: (e as Error).message, tone: 'danger' }); }
    setBusy(false);
  }

  const add = (e: React.FormEvent) => {
    e.preventDefault();
    void run(async () => {
      const r = await addServer({ ...draft, url: draft.url.trim(), silo_api_url: draft.type === 'silo' ? draft.silo_api_url.trim() : null });
      window.location.href = `${r.path}#/setup`;
    });
  };
  const set = (patch: Partial<typeof EMPTY>) => setDraft({ ...draft, ...patch });

  if (err) return <ErrorState title="Could not load the servers" description={err} />;
  return (
    <div>
      <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', alignItems: 'center', justifyContent: 'space-between', margin: '12px 0' }}>
        <span style={{ color: 'var(--text-muted)', flex: '1 1 260px' }}>
          Each media server has its own libraries, settings, history and schedules. The login is shared. With two or more, you
          switch between them at the top of the menu.
        </span>
        <Button variant="primary" onClick={() => setAdding(!adding)}>{adding ? 'Cancel' : 'Add server'}</Button>
      </div>
      <div style={{ display: 'grid', gap: 16 }}>
        {adding && (
          <Card>
            <CardHeader title="Add server" />
            <form onSubmit={add} style={{ display: 'grid', gap: 12, maxWidth: 520 }}>
              <Input label="Name" required maxLength={40} value={draft.name} placeholder="Living room" onChange={(e) => set({ name: e.target.value })} />
              <Select label="Type" value={draft.type} options={TYPES} onChange={(e) => set({ type: e.target.value })} />
              <Input label="Address" required type="url" value={draft.url} placeholder="http://192.168.1.10:8096" onChange={(e) => set({ url: e.target.value })} />
              {draft.type === 'silo' && (
                <Input label="Silo web address" required type="url" value={draft.silo_api_url} placeholder="http://192.168.1.10:8080" onChange={(e) => set({ silo_api_url: e.target.value })} />
              )}
              <Input label="API key" type="password" autoComplete="off" value={draft.api_key} onChange={(e) => set({ api_key: e.target.value })} />
              <p style={{ color: 'var(--text-muted)', margin: 0 }}>
                It starts as a dry run with every library off. Language, sources with their keys and overlay
                profiles are copied from the first server; after that the two are independent. If two servers share
                media folders, the one that wrote a file first keeps it, and the other leaves that file alone.
              </p>
              <div><Button type="submit" variant="primary" loading={busy}>Add and set up</Button></div>
            </form>
          </Card>
        )}
        {rows === null ? <Skeleton height={120} /> : rows.map((s) => (
          <Card key={s.id}>
            <div style={{ display: 'flex', gap: 12, alignItems: 'center', flexWrap: 'wrap' }}>
              <div style={{ flex: '1 1 220px', minWidth: 0 }}>
                {renaming?.id === s.id ? (
                  <form style={{ display: 'flex', gap: 8, alignItems: 'end' }} onSubmit={(e) => {
                    e.preventDefault();
                    void run(async () => { await renameServer(s.id, renaming.name); setRenaming(null); await load(); window.dispatchEvent(new Event('fm-servers')); });
                  }}>
                    <Input label="Name" autoFocus required maxLength={40} value={renaming.name} onChange={(e) => setRenaming({ id: s.id, name: e.target.value })} />
                    <Button type="submit" size="sm" disabled={busy}>Save</Button>
                    <Button type="button" size="sm" variant="ghost" onClick={() => setRenaming(null)}>Cancel</Button>
                  </form>
                ) : <strong>{s.name}</strong>}
                <div style={{ color: 'var(--text-muted)', overflowWrap: 'anywhere' }}>
                  {s.error ? `Could not be loaded: ${s.error}` : `${TYPES.find((t) => t.value === s.type)?.label} · ${s.url}`}
                </div>
              </div>
              {s.id === current && <Badge tone="accent">Shown now</Badge>}
              {s.active && <Badge tone="accent">Running</Badge>}
              {s.dry_run !== null && <Badge tone={s.dry_run ? 'warn' : 'ok'}>{s.dry_run ? 'DRY RUN' : 'LIVE'}</Badge>}
              {!s.error && <span>{s.libraries} {s.libraries === 1 ? 'library' : 'libraries'} on</span>}
              {s.score !== null && <span>Health {s.score}</span>}
              {s.path && s.id !== current && <a className="fm-btn fm-btn--md" href={`${s.path}#/overview`}>Open</a>}
              {!s.error && <Button variant="ghost" disabled={busy} onClick={() => setRenaming({ id: s.id, name: s.name })}>Rename</Button>}
              {s.id !== 'main' && s.id !== current && <Button variant="ghost" disabled={busy} onClick={() => setRemoving(s.id)}>Remove</Button>}
            </div>
            {removing === s.id && (
              <div role="alert" style={{ marginTop: 12 }}>
                <p>Remove {s.name} from Finmeta? Its schedules stop. Your media files, and everything on the media server, stay as they are.
                  Its settings and history are moved to the servers-removed folder in Finmeta's config folder, not deleted.</p>
                <div style={{ display: 'flex', gap: 8 }}>
                  <Button variant="danger" loading={busy} onClick={() => void run(async () => {
                    await removeServer(s.id); setRemoving(null); await load(); window.dispatchEvent(new Event('fm-servers'));
                  })}>Remove</Button>
                  <Button variant="ghost" disabled={busy} onClick={() => setRemoving(null)}>Keep</Button>
                </div>
              </div>
            )}
          </Card>
        ))}
      </div>
    </div>
  );
}

export default ServersPage;
