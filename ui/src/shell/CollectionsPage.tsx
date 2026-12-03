import React, { useState } from 'react';
import { PageHeader, Tabs } from '../ui';
import CollectionsPanel from '../components/CollectionsPanel';
import JellyfinCollections from '../components/JellyfinCollections';
import { useServerInfo } from '../serverCaps';

// Own sidebar entry (operator 2026-11-30); was a tab under Automation.
type Section = 'jellyfin' | 'finmeta';

export function CollectionsPage(): React.ReactElement {
  const [section, setSection] = useState<Section>('jellyfin');
  const { caps, name: server } = useServerInfo();
  if (caps && !caps.includes('collections')) {
    return (
      <div>
        <PageHeader title="Collections" description="Your media server does not support collections (yet)." />
      </div>
    );
  }
  return (
    <div>
      <PageHeader title="Collections" description={`Every collection in ${server}, plus the ones Finmeta builds for you.`} />
      <Tabs
        aria-label="Collections sections"
        items={[
          { id: 'jellyfin', label: `In ${server}` },
          { id: 'finmeta', label: 'Presets & your rules' },
        ]}
        activeId={section}
        onChange={(id) => setSection(id as Section)}
      />
      <div style={{ marginTop: 16 }}>
        {section === 'jellyfin' && <JellyfinCollections />}
        {section === 'finmeta' && <CollectionsPanel />}
      </div>
    </div>
  );
}

export default CollectionsPage;
