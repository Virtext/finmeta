import React, { useState } from 'react';
import { PageHeader, Tabs } from '../ui';
import SchedulesPanel from '../components/SchedulesPanel';
import TrendingPanel from '../components/TrendingPanel';

// SPEC_S14_UI.md §4 grouped these under one "Automation" sidebar entry (Collections got its
// own page 2026-11-30, shell/CollectionsPage.tsx)
// ("they are both scheduled list-driven features"). Per §4b, a panel that
// hasn't been individually redesigned yet is SHARED, not rebuilt or faked --
// these are fully self-contained (no props from their old home inside
// SettingsPage) and 100% real here; they just carry their classic styling
// until a later pass gives each its own modern treatment.

type Section = 'schedules' | 'trending';

export function AutomationPage(): React.ReactElement {
  const [section, setSection] = useState<Section>('schedules');
  return (
    <div>
      <PageHeader title="Automation" description="Scheduled runs and trending lists." />
      <Tabs
        aria-label="Automation sections"
        items={[
          { id: 'schedules', label: 'Schedules' },
          { id: 'trending', label: 'Trending' },
        ]}
        activeId={section}
        onChange={(id) => setSection(id as Section)}
      />
      <div style={{ marginTop: 16 }}>
        {section === 'schedules' && <SchedulesPanel />}
        {section === 'trending' && <TrendingPanel />}
      </div>
    </div>
  );
}

export default AutomationPage;
