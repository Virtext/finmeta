import React, { useEffect, useState } from 'react';
import { Card, CardBody, CardHeader, PageHeader, Tabs } from '../ui';
import { getConfig } from '../api';
import { navigate } from './router';

// S9h1 (2.3.0): first-time setup, step by step. Static text on purpose -- every
// step links to the page that does it, so nothing here can drift from a second
// copy of a setting. Server facts are the measured ones in docs/SERVER_CAPABILITIES.md.

type ServerType = 'jellyfin' | 'emby' | 'silo';

const SERVER_TABS = [
  { id: 'jellyfin', label: 'Jellyfin' },
  { id: 'emby', label: 'Emby' },
  { id: 'silo', label: 'Silo' },
];

const code = (s: string) => <code className="fm-mono">{s}</code>;

function Go({ to, children }: { to: string; children: React.ReactNode }): React.ReactElement {
  return <a href={`#${to}`} onClick={(e) => { e.preventDefault(); navigate(to); }}>{children}</a>;
}

function Step({ n, title, children }: { n: number; title: string; children: React.ReactNode }) {
  return (
    <Card style={{ marginBottom: 16 }}>
      <CardHeader title={`${n}. ${title}`} />
      <CardBody>{children}</CardBody>
    </Card>
  );
}

function ServerConnection({ type }: { type: ServerType }): React.ReactElement {
  if (type === 'silo') {
    return (
      <ul>
        <li><strong>URL</strong>: Silo's Jellyfin-compatible port (inside Silo's container it is
          {' '}{code('8096')}). Finmeta reads items and images there.</li>
        <li><strong>Silo web URL</strong>: Silo's web port (container port {code('8080')}). Finmeta
          gets the real file paths, refreshes and collections from its {code('/api/v2')}.</li>
        <li><strong>API key</strong>: an admin API key from Silo (it starts with {code('sa_')}).
          The same key works on both ports.</li>
        <li>Silo's {code('/api/v2')} is pre-release. Finmeta checks its API version and stops
          with a clear message if Silo moves to a version Finmeta does not know.</li>
      </ul>
    );
  }
  return (
    <ul>
      <li><strong>URL</strong>: the address you open {type === 'emby' ? 'Emby' : 'Jellyfin'} on, for
        example {code(type === 'emby' ? 'http://emby:8096' : 'http://jellyfin:8096')}.
        {type === 'emby' && <> Leave out {code('/emby')}: Finmeta adds it.</>} Behind a reverse
        proxy with a sub-path, put the sub-path in <strong>Base path</strong>.</li>
      <li><strong>API key</strong>: create one in {type === 'emby' ? 'Emby' : 'Jellyfin'}'s admin
        dashboard under API keys. You can also set it with the {code(type === 'emby' ? 'EMBY_API_KEY' : 'JELLYFIN_API_KEY')}
        {' '}environment variable.</li>
    </ul>
  );
}

function PathMappings({ type }: { type: ServerType }): React.ReactElement {
  const server = type === 'emby' ? 'Emby' : type === 'silo' ? 'Silo' : 'Jellyfin';
  return (
    <>
      <p>
        Finmeta writes posters, NFOs and theme songs next to your media files. It gets each file's
        path from {server}, and that path is how {server} sees the file inside its own container.
        A path mapping tells Finmeta where the same folder is inside Finmeta's container.
      </p>
      <ul>
        <li><strong>{server} path</strong>: {type === 'silo'
          ? <>the folder of a Silo library, as Silo's library settings show it (for example
            {' '}{code('/mnt/media')}). Do <strong>not</strong> use the {code('/silo/…')} paths the
            Jellyfin-compatible port shows: those are not real files. Finmeta asks Silo's web API for
            the real paths, for movies, series, seasons and episodes.</>
          : <>the library folder as {server} lists it in its library settings (for example
            {' '}{code('/media')}).</>}</li>
        <li><strong>Local path</strong>: the same folder inside Finmeta's container, as you mounted
          it there (for example {code('/media')}). It must be writable for Finmeta; {server} itself
          can keep a read-only mount.</li>
      </ul>
      <p>
        Example: {server} mounts the share as {code(type === 'silo' ? '/mnt/media' : '/media')} and
        Finmeta mounts the same share as {code('/data/media')} → one mapping
        {' '}{code(`${type === 'silo' ? '/mnt/media' : '/media'} → /data/media`)}. A file whose path has
        no mapping is skipped, never guessed. Settings warns when a local path does not exist.
      </p>
      <p>Set them in <Go to="/settings">Settings</Go> › General › path_mappings. <b>Detect</b> there
        looks for one file per library under Finmeta's mounts and suggests the mapping for you to add.</p>
    </>
  );
}

export function SetupGuidePage(): React.ReactElement {
  const [type, setType] = useState<ServerType>('jellyfin');
  useEffect(() => {
    getConfig().then((d) => {
      const t = d.parsed?.server?.type;
      if (t === 'emby' || t === 'silo' || t === 'jellyfin') setType(t);
    }).catch(() => {});
  }, []);
  const server = SERVER_TABS.find((s) => s.id === type)?.label ?? 'Jellyfin';

  return (
    <div style={{ maxWidth: 880 }}>
      <PageHeader title="Setup guide"
        description="From a fresh install to the first safe apply. Each step links to where you do it." />
      <div style={{ marginBottom: 16 }}>
        <Tabs aria-label="Media server" items={SERVER_TABS} activeId={type}
          onChange={(id) => setType(id as ServerType)} />
      </div>

      <Step n={1} title={`Connect ${server}`}>
        <p>In <Go to="/settings">Settings</Go> › Local services › Media server, pick
          {' '}<strong>Server type</strong> {server} and fill in:</p>
        <ServerConnection type={type} />
        <p>Press <strong>Test</strong>. It says so when the URL belongs to another server type.</p>
      </Step>

      <Step n={2} title="Path mappings">
        <PathMappings type={type} />
      </Step>

      <Step n={3} title="Metadata sources">
        <p>A TMDb API key is required (free at themoviedb.org). fanart.tv, OMDb and MDBList are
          optional extras for more artwork and ratings. Add keys in <Go to="/settings">Settings</Go>
          {' '}› External services, or with environment variables.</p>
      </Step>

      <Step n={4} title="Choose libraries">
        <p>Your server's movie and TV libraries are added on their own, switched off. In <Go to="/profiles">Profiles</Go>, switch
          {' '}<strong>Managed by Finmeta</strong> on for one small library first, and pick an
          overlay profile for it (or none).</p>
      </Step>

      <Step n={5} title="Look before anything is written">
        <p>{code('dry_run')} is on by default: Finmeta plans but writes nothing. Run a plan from
          {' '}<Go to="/library">Library</Go> and check the preview. Then turn {code('dry_run')} off in
          {' '}<Go to="/settings">Settings</Go> › General and apply that one library.</p>
        <p>Every apply backs up what it overwrites. <Go to="/activity">Activity</Go> shows each run
          and its run id; to undo one, run the undo command in Finmeta's container, for example
          {' '}{code('docker exec finmeta finmeta undo <run id> --config /config/config.yml')}. Undo restores files;
          collections a run created stay on the server.</p>
      </Step>

      <Step n={6} title="Avoid tug-of-war with other tools">
        <ul>
          <li>Sonarr/Radarr: turn their metadata (Kodi/Emby) off, or they overwrite the files
            Finmeta writes. Finmeta never overwrites an NFO another tool wrote.</li>
          <li>{server}: check whether it saves artwork or NFOs into the media folders; let one tool
            own them.</li>
        </ul>
      </Step>

      <Step n={7} title="Optional: keep it up to date">
        <ul>
          <li>Schedules in <Go to="/automation">Automation</Go> run plans and applies on a timer.</li>
          <li>{type === 'silo'
            ? 'Webhooks are not available with Silo; scheduled runs pick up new titles.'
            : <>A webhook applies new titles as soon as {server} adds them: <Go to="/settings">Settings</Go>
              {' '}› Local services › Webhook has the steps for {server}.</>}</li>
        </ul>
      </Step>
    </div>
  );
}

export default SetupGuidePage;
