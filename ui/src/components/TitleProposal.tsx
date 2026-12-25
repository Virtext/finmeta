// The assistant's corrections for one title. The user can change them, and saves them with a click:
// values become field locks (what Finmeta's NFO writes), a new match is saved the same way as Fix match.
import { useEffect, useState } from 'react';
import { fixMatch, getConfig, lockField, proxyUrl, startRun, type AssistantAnswer } from '../api';
import { Button, Card, CardHeader, Input, Textarea } from '../ui';
import { LABELS, show } from './FieldLocks';

export default function TitleProposal({ proposal: p, onDone }: {
  proposal: NonNullable<AssistantAnswer['proposal']>; onDone: () => void;
}) {
  const id = p.item_id!;
  const [values, setValues] = useState<Record<string, string>>(
    () => Object.fromEntries(Object.entries(p.fields ?? {}).map(([f, v]) => [f, show(v)])));
  const [state, setState] = useState<'open' | 'saved' | 'applying'>('open');
  const [dryRun, setDryRun] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => { getConfig().then((c) => setDryRun(c.parsed?.dry_run !== false)).catch(() => {}); }, []);

  async function act(work: () => Promise<unknown>, next: typeof state) {
    setBusy(true); setErr(null);
    try { await work(); setState(next); } catch (e) { setErr((e as Error).message); }
    setBusy(false);
  }
  const chosen = Object.entries(values).filter(([, v]) => v.trim());
  const save = async () => {
    if (p.match) await fixMatch(id, p.match.tmdb_id);
    for (const [f, v] of chosen) {
      await lockField(id, f, f === 'genres' ? v.split(',').map((g) => g.trim()).filter(Boolean) : v);
    }
  };

  return (
    <Card>
      <CardHeader title={`Proposal: Correct ${p.name}`} />
      <div style={{ display: 'grid', gap: 12, marginBottom: 12 }}>
        <p style={{ margin: 0, color: 'var(--text-muted)' }}>Library: {p.library}</p>
        {p.match && (
          <div style={{ display: 'flex', gap: 12 }}>
            {p.match.poster && <img src={proxyUrl('poster', p.match.poster)} alt="" width={60} />}
            <div>
              <strong>{p.match.title}</strong> <span className="muted">{p.match.year || 'no year'} · TMDb {p.match.tmdb_id}</span>
              <p className="muted" style={{ margin: 0 }}>{p.why}</p>
            </div>
          </div>
        )}
        {Object.keys(values).map((f) => {
          const Field: React.ElementType = f === 'plot' ? Textarea : Input;
          return (
            <div key={f} style={{ maxWidth: 520 }}>
              <Field label={LABELS[f] ?? f} value={values[f]} disabled={busy || state !== 'open'}
                     onChange={(e: { target: { value: string } }) => setValues({ ...values, [f]: e.target.value })} />
              <span className="muted">Now: {show(p.current?.[f])}</span>
            </div>
          );
        })}
        {p.not_written && (
          <div className="banner" role="note">
            Saving this will not change the server yet: {p.not_written}.
          </div>
        )}
        {err && <div className="field-msg err" role="alert">{err}</div>}
      </div>
      <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
        {state === 'open' && <>
          <Button variant="primary" loading={busy} disabled={!p.match && !chosen.length} onClick={() => void act(save, 'saved')}>Save</Button>
          <Button variant="ghost" disabled={busy} onClick={onDone}>Drop it</Button>
        </>}
        {state === 'saved' && !p.not_written && (
          <Button variant="primary" loading={busy} disabled={dryRun}
                  title={dryRun ? 'dry_run is true: set it to false in config to write files' : undefined}
                  onClick={() => void act(() => startRun('apply', id), 'applying')}>Apply now</Button>
        )}
        {state !== 'open' && (
          <span role="status" className="muted">
            {state === 'applying' ? 'Apply started. Follow it under Activity.'
              : p.not_written ? 'Saved in Finmeta.' : 'Saved. It reaches the server when the title is applied.'}
          </span>
        )}
      </div>
    </Card>
  );
}
