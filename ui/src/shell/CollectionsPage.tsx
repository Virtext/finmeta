import React, { useState } from 'react';
import { PageHeader, Tabs } from '../ui';
import CollectionsPanel from '../components/CollectionsPanel';
import JellyfinCollections from '../components/JellyfinCollections';

// Own sidebar entry (operator 2026-11-30); was a tab under Automation.
type Section = 'jellyfin' | 'finmeta';

export function CollectionsPage(): React.ReactElement {
  const [section, setSection] = useState<Section>('jellyfin');
  return (
    <div>
      <PageHeader title="Collections" description="Every collection in Jellyfin, plus the ones Finmeta builds for you." />
      <Tabs
        aria-label="Collections sections"
        items={[
          { id: 'jellyfin', label: 'In Jellyfin' },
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
