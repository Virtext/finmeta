import React, { useEffect, useState } from 'react';
import * as YAML from 'js-yaml';
import {
  askAssistant, deleteSecret, getAssistantModels, getConfig, getHelp, getPlaylistUsers, getSecrets,
  putConfig, putSecret, startRun, type AssistantAnswer, type AssistantMessage,
} from '../api';
import TitleProposal from '../components/TitleProposal';
import { NO_RULES, RuleInputs, rulesFromDoc, rulesToDoc, type Rules } from '../components/RuleInputs';
import { Button, Card, CardHeader, Input, PageHeader, Select, Textarea, useToast } from '../ui';
import type { HelpResp, SecretView } from '../types';
import { navigate } from './router';

// The model only proposes. Everything shown here can be changed first, and is
// saved or started by the user's own click, through the same API as the rest.
const EXAMPLES = [
  'A collection with horror films from the 90s',
  'A playlist with the 15 best comedies after 2015',
  'What should I fix first?',
];
const TITLE_EXAMPLE = 'Is the data for The Matrix right?';   // needs match suggestions on
const SORTS = [
  { value: 'rating_desc', label: 'Best rated first' }, { value: 'rating_asc', label: 'Lowest rated first' },
  { value: 'year_desc', label: 'Newest first' }, { value: 'year_asc', label: 'Oldest first' },
  { value: 'title', label: 'Title A–Z' },
];

interface Setup { enabled: boolean; url: string; model: string; suggest_matches: boolean; timeout: number }

async function changeConfig(change: (doc: any) => void) {
  const doc = (YAML.load((await getConfig()).yaml) as any) ?? {};
  change(doc);
  await putConfig(YAML.dump(doc, { noRefs: true, lineWidth: -1 }));
}

function SetupCard({ setup, onSaved }: { setup: Setup; onSaved: (s: Setup) => void }) {
  const toast = useToast();
  const [draft, setDraft] = useState(setup);
  const [help, setHelp] = useState<HelpResp['help']>({});
  const [secret, setSecret] = useState<SecretView | null>(null);
  const [key, setKey] = useState('');
  const [models, setModels] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  const loadSecret = () => getSecrets().then((r) => setSecret(r.secrets.assistant_key ?? null)).catch(() => {});
  useEffect(() => {
    getHelp().then((r) => setHelp(r.help)).catch(() => {});
    void loadSecret();
    if (setup.url) getAssistantModels().then((r) => setModels(r.models)).catch(() => {});  // Test says why it fails
  }, []);

  async function run(work: () => Promise<void>) {
    setBusy(true);
    try { await work(); } catch (e) { toast.push({ message: (e as Error).message, tone: 'danger' }); }
    setBusy(false);
  }

  const save = (next: Setup) => run(async () => {
    await changeConfig((doc) => { doc.assistant = { ...doc.assistant, ...next }; });
    if (key.trim()) { await putSecret('assistant_key', key.trim()); setKey(''); await loadSecret(); }
    if (next.url !== setup.url) setModels([]);
    setDraft(next); onSaved(next);
    toast.push({ message: 'Saved', tone: 'ok' });
  });

  const test = () => run(async () => {
    const found = (await getAssistantModels()).models;
    setModels(found);
    toast.push({ message: found.length ? `Connected: ${found.length} model${found.length === 1 ? '' : 's'}. Choose one under Model.` : 'Connected, but no models are listed', tone: 'ok' });
  });

  const changed = draft.url !== setup.url || draft.model !== setup.model || draft.timeout !== setup.timeout || !!key.trim();
  return (
    <Card>
      <CardHeader title="Model" />
      <p style={{ color: 'var(--text-muted)', margin: '0 0 12px' }}>{help['assistant.enabled']?.long}</p>
      <div style={{ display: 'grid', gap: 12, maxWidth: 520 }}>
        <Input label="Address" placeholder="http://192.168.1.10:11434/v1" value={draft.url} disabled={busy}
               help={help['assistant.url']?.long} onChange={(e) => setDraft({ ...draft, url: e.target.value })} />
        {models.length ? (
          <Select label="Model" value={draft.model} disabled={busy} help={help['assistant.model']?.long}
                  onChange={(e) => setDraft({ ...draft, model: e.target.value })}
                  options={[{ value: '', label: 'Choose a model' },
                    ...[...new Set([...models, ...(draft.model ? [draft.model] : [])])].map((m) => ({ value: m, label: m }))]} />
        ) : (
          <Input label="Model" value={draft.model} disabled={busy} help={help['assistant.model']?.long}
                 onChange={(e) => setDraft({ ...draft, model: e.target.value })} />
        )}
        <Input label="Wait at most (seconds)" type="number" min={5} max={600} value={String(draft.timeout)} disabled={busy}
               help={help['assistant.timeout']?.long} onChange={(e) => setDraft({ ...draft, timeout: Number(e.target.value) })} />
        <Input label="API key (optional)" type="password" autoComplete="off" value={key} disabled={busy || secret?.locked}
               placeholder={secret?.configured ? 'saved, type to replace' : ''} help={secret?.help}
               onChange={(e) => setKey(e.target.value)} />
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <Button variant="primary" disabled={!changed} loading={busy} onClick={() => void save(draft)}>Save</Button>
          <Button disabled={busy || changed || !setup.url} onClick={() => void test()}>Test and list models</Button>
          <Button disabled={busy || changed || !setup.url || !setup.model}
                  onClick={() => void save({ ...draft, enabled: !setup.enabled })}>
            {setup.enabled ? 'Turn off' : 'Turn on'}
          </Button>
          {secret?.source === 'ui' && (
            <Button variant="ghost" disabled={busy}
                    onClick={() => void run(async () => { await deleteSecret('assistant_key'); await loadSecret(); })}>
              Remove key
            </Button>
          )}
        </div>
        <div>
          <Button disabled={busy || changed || !setup.enabled} aria-pressed={setup.suggest_matches}
                  onClick={() => void save({ ...draft, suggest_matches: !setup.suggest_matches })}>
            {setup.suggest_matches ? 'Turn off match suggestions' : 'Turn on match suggestions'}
          </Button>
          <p style={{ color: 'var(--text-muted)', margin: '8px 0 0' }}>{help['assistant.suggest_matches']?.long}</p>
        </div>
      </div>
    </Card>
  );
}

function Proposal({ answer, onDone }: { answer: AssistantAnswer; onDone: () => void }) {
  const toast = useToast();
  const p = answer.proposal!;
  const [name, setName] = useState(p.name ?? '');
  const [library, setLibrary] = useState(p.library ?? '');
  const [rules, setRules] = useState<Rules>(p.filter ? rulesFromDoc(p.filter) : NO_RULES);
  const [limit, setLimit] = useState(String(p.limit ?? 20));
  const [sort, setSort] = useState(p.sort ?? 'rating_desc');
  const [user, setUser] = useState('');
  const [users, setUsers] = useState<string[]>([]);
  const [libs, setLibs] = useState<Record<string, { type?: string }>>({});
  const [busy, setBusy] = useState(false);
  const playlist = answer.action === 'playlist';
  const isRun = answer.action === 'plan' || answer.action === 'scan';
  if (answer.action === 'fix_matches') {
    return (
      <Card>
        <CardHeader title="Proposal: Fix wrong matches" />
        <p>In Health, press “Let the assistant look”. It suggests what to do with each title, and nothing changes before you approve.</p>
        <div style={{ display: 'flex', gap: 8 }}>
          <Button variant="primary" onClick={() => navigate('/health/metadata')}>Open the list</Button>
          <Button variant="ghost" onClick={onDone}>Drop it</Button>
        </div>
      </Card>
    );
  }

  useEffect(() => {
    getConfig().then((c) => setLibs(c.parsed?.libraries ?? {})).catch(() => {});
    if (playlist) getPlaylistUsers().then((r) => setUsers(r.users)).catch((e) => toast.push({ message: (e as Error).message, tone: 'danger' }));
  }, [playlist]);

  async function accept() {
    setBusy(true);
    try {
      if (isRun) {
        await startRun(answer.action, undefined, p.library ?? undefined);
        navigate(answer.action === 'scan' ? '/health' : '/activity');
        return;
      }
      const filter = rulesToDoc(rules);
      const key = playlist ? 'playlists' : 'collections';
      await changeConfig((doc) => {
        const rows = (doc[key] ??= []);
        if (rows.some((r: any) => r.name === name.trim())) throw new Error(`You already have one named "${name.trim()}"`);
        rows.push(playlist
          ? { name: name.trim(), user, library, limit: Number(limit), sort, ...(Object.keys(filter).length ? { filter } : {}) }
          : { type: 'filter', name: name.trim(), library, filter });
      });
      toast.push({ message: `Saved "${name.trim()}". It is made on the next apply of the whole library.`, tone: 'ok' });
      onDone();
    } catch (e) {
      toast.push({ message: (e as Error).message, tone: 'danger' });
      setBusy(false);
    }
  }

  const ready = isRun || (name.trim() && library && (playlist
    ? user && Number.isInteger(Number(limit)) && Number(limit) >= 1
    : Object.keys(rulesToDoc(rules)).length));
  const title = { collection: 'New collection', playlist: 'New playlist', plan: 'Make a plan', scan: 'Scan for problems', title: '', answer: '' }[answer.action];
  const choices = Object.keys(libs).filter((l) => !playlist || libs[l].type === 'movies');
  return (
    <Card>
      <CardHeader title={`Proposal: ${title}`} />
      {isRun ? (
        <p>{p.library ? `Library: ${p.library}.` : 'All libraries.'} This only reads, it changes no files.</p>
      ) : (
        <div style={{ display: 'grid', gap: 12, marginBottom: 12 }}>
          <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap' }}>
            <Input label="Name" value={name} onChange={(e) => setName(e.target.value)} />
            <Select label="Library" value={library} onChange={(e) => setLibrary(e.target.value)}
                    options={(choices.length ? choices : [library]).map((l) => ({ value: l, label: l }))} />
            {playlist && <>
              <Select label="User" value={user} onChange={(e) => setUser(e.target.value)}
                      options={[{ value: '', label: 'Choose a user' }, ...users.map((u) => ({ value: u, label: u }))]} />
              <Input label="Number of films" type="number" min={1} value={limit} onChange={(e) => setLimit(e.target.value)} />
              <Select label="Order" value={sort} onChange={(e) => setSort(e.target.value)} options={SORTS} />
            </>}
          </div>
          <RuleInputs rules={rules} disabled={busy} tv={libs[library]?.type === 'tvshows'}
                      onChange={(patch) => setRules({ ...rules, ...patch })} />
        </div>
      )}
      <div style={{ display: 'flex', gap: 8 }}>
        <Button variant="primary" disabled={!ready} loading={busy} onClick={() => void accept()}>{isRun ? 'Start' : 'Save'}</Button>
        <Button variant="ghost" disabled={busy} onClick={onDone}>Drop it</Button>
      </div>
    </Card>
  );
}

export function AssistantPage(): React.ReactElement {
  const [setup, setSetup] = useState<Setup | null>(null);
  const [text, setText] = useState('');
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  // The conversation. An answer goes back to the model as it was given, so "make it 20" has something to change.
  const [talk, setTalk] = useState<(AssistantMessage & { reply?: string })[]>([]);
  const [answer, setAnswer] = useState<AssistantAnswer | null>(null);

  useEffect(() => {
    getConfig().then((c) => {
      const a = c.parsed?.assistant ?? {};
      setSetup({ enabled: !!a.enabled, url: a.url ?? '', model: a.model ?? '', suggest_matches: !!a.suggest_matches, timeout: a.timeout ?? 300 });
    }).catch((e) => setErr((e as Error).message));
  }, []);

  async function ask(e: React.FormEvent) {
    e.preventDefault();
    const said: AssistantMessage = { role: 'user', text: text.trim() };
    setBusy(true); setErr(null); setAnswer(null); setText(''); setTalk([...talk, said]);
    try {
      const a = await askAssistant(said.text, talk.slice(-20).map(({ role, text: t }) => ({ role, text: t })));
      setTalk([...talk, said, {
        role: 'assistant', reply: a.reply || 'Here is a proposal.',
        text: JSON.stringify({ action: a.action, reply: a.reply, ...a.proposal }).slice(0, 8000),
      }]);
      setAnswer(a);
    } catch (x) {
      setErr((x as Error).message); setTalk(talk); setText(said.text);
    }
    setBusy(false);
  }
  const done = () => setAnswer(null);

  return (
    <div>
      <PageHeader title="Assistant" description="Say what you want. You get a proposal, and nothing happens before you accept it." />
      <div style={{ display: 'grid', gap: 16 }}>
        <div aria-live="polite" style={{ display: 'grid', gap: 12 }}>
          {talk.map((m, i) => (
            <div key={i} style={{ display: 'grid', justifyItems: m.role === 'user' ? 'end' : 'start' }}>
              <div style={{ maxWidth: 'min(100%, 70ch)' }}>
                <Card style={m.role === 'user' ? { background: 'var(--surface-2)' } : undefined}>
                  <span className="muted">{m.role === 'user' ? 'You' : 'Assistant'}</span>
                  <p style={{ margin: 0, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{m.reply ?? m.text}</p>
                </Card>
              </div>
            </div>
          ))}
          {busy && <p style={{ margin: 0 }}>Waiting for the model… The first answer can take a few minutes if the model has to be loaded.</p>}
        </div>
        {answer?.proposal && (answer.action === 'title'
          ? <TitleProposal key={talk.length} proposal={answer.proposal} onDone={done} />
          : <Proposal key={talk.length} answer={answer} onDone={done} />)}
        {err && <div className="banner error-banner" role="alert">{err}</div>}
        {setup?.enabled && (
          <Card>
            <form onSubmit={(e) => void ask(e)} style={{ display: 'grid', gap: 10 }}>
              <Textarea label={talk.length ? 'Reply or ask something else' : 'What do you want?'} rows={3} maxLength={2000} value={text} disabled={busy}
                        onChange={(e) => setText(e.target.value)} />
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <Button type="submit" variant="primary" loading={busy} disabled={!text.trim()}>Ask</Button>
                {talk.length > 0 && (
                  <Button type="button" variant="ghost" disabled={busy}
                          onClick={() => { setTalk([]); setAnswer(null); setErr(null); }}>New conversation</Button>
                )}
                {!talk.length && [...EXAMPLES, ...(setup.suggest_matches ? [TITLE_EXAMPLE] : [])].map((x) => (
                  <Button key={x} type="button" variant="ghost" size="sm" disabled={busy} onClick={() => setText(x)}>{x}</Button>
                ))}
              </div>
            </form>
          </Card>
        )}
        {setup && <SetupCard setup={setup} onSaved={setSetup} />}
      </div>
    </div>
  );
}

export default AssistantPage;
