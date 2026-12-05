import React from 'react';
import SettingsPage from '../components/SettingsPage';
import { navigate } from './router';

// Settings shares the full SettingsPage. Libraries/Schedules/Trending/
// Collections/Overlays live on their own pages (Profiles/Automation/Overlay Studio).
export function SettingsShell(): React.ReactElement {
  return <SettingsPage onBack={() => navigate('/overview')} />;
}

export default SettingsShell;
