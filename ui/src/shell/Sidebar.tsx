import React, { useEffect, useState } from 'react';
import { Icon, IconName } from '../ui';
import { navigate } from './router';
import { getLatestScan, getWhatsNew, getServers, type ServerRow } from '../api';
import { SEEN_EVENT, readSeen } from './WhatsNewPage';
import { useServerCaps } from '../serverCaps';
import { GROUP_LABELS, GROUP_ORDER } from '../components/HealthPage';

interface NavItem { id: string; label: string; icon: IconName; path: string; }

// IA per SPEC_S14_UI.md §4. Only Overview is wired to a real page right now
// (P2); every other entry routes to an honest "not rebuilt yet" page rather
// than being omitted or faked.
const NAV: NavItem[] = [
  { id: 'overview', label: 'Overview', icon: 'overview', path: '/overview' },
  { id: 'library', label: 'Library', icon: 'library', path: '/library' },
  { id: 'artwork', label: 'Artwork', icon: 'artwork', path: '/artwork' },
  { id: 'overlays', label: 'Overlays', icon: 'overlays', path: '/overlays' },
  { id: 'profiles', label: 'Profiles', icon: 'profiles', path: '/profiles' },
  { id: 'packs', label: 'Packs', icon: 'packs', path: '/packs' },
  { id: 'collections', label: 'Collections', icon: 'collections', path: '/collections' },
  { id: 'assistant', label: 'Assistant', icon: 'assistant', path: '/assistant' },
  { id: 'automation', label: 'Automation', icon: 'automation', path: '/automation' },
  { id: 'activity', label: 'Activity', icon: 'activity', path: '/activity' },
  // 2026-11-10: every scan group needed a modern destination, not just
  // artwork (shell/HealthShell.tsx wraps the shared HealthPage.tsx).
  { id: 'health', label: 'Health', icon: 'health', path: '/health' },
  { id: 'settings', label: 'Settings', icon: 'settings', path: '/settings' },
  { id: 'setup', label: 'Setup guide', icon: 'check', path: '/setup' },
  { id: 'whats-new', label: "What's new", icon: 'clock', path: '/whats-new' },
];

export interface SidebarProps {
  activePath: string;
  /** Below the 900px breakpoint the sidebar is an off-canvas drawer
   * (shell.css) instead of a permanent column -- these control it. */
  mobileOpen?: boolean;
  onMobileClose?: () => void;
}

/** Under Health while it is open: one entry per check group with findings in
 *  the latest scan (2026-11-28, operator-requested), so each group is its own page. */
function HealthSubnav({ activePath }: { activePath: string }): React.ReactElement {
  const [counts, setCounts] = useState<Record<string, number>>({});
  useEffect(() => {
    getLatestScan().then((r) => setCounts(r.counts?.by_group ?? {})).catch(() => {});
  }, [activePath]);
  const current = activePath.split('/')[2] || '';
  const total = Object.values(counts).reduce((a, b) => a + b, 0);
  const entries: [string, string, number][] = [
    ['', 'All findings', total],
    ...GROUP_ORDER.filter((g) => counts[g]).map((g): [string, string, number] => [g, GROUP_LABELS[g], counts[g]]),
  ];
  return (
    <div className="fm-subnav">
      {entries.map(([g, label, n]) => (
        <button key={g || 'all'}
                className={['fm-subnav__item', g === current ? 'fm-subnav__item--active' : ''].filter(Boolean).join(' ')}
                onClick={() => navigate(g ? `/health/${g}` : '/health')}>
          <span>{label}</span><span className="fm-subnav__n">{n}</span>
        </button>
      ))}
    </div>
  );
}

function useWhatsNew(): { current: string; summary: string; dot: boolean } | null {
  const [info, setInfo] = useState<{ current: string; summary: string } | null>(null);
  const [seen, setSeen] = useState<string | null>(readSeen);
  useEffect(() => {
    getWhatsNew().then((r) => setInfo({ current: r.current, summary: (r.versions[0]?.summary ?? '').replace(/\*\*|`/g, '') })).catch(() => {});
    const onSeen = () => setSeen(readSeen());
    window.addEventListener(SEEN_EVENT, onSeen);
    return () => window.removeEventListener(SEEN_EVENT, onSeen);
  }, []);
  return info && { ...info, dot: info.current !== seen };
}

/** Which media server is shown; hidden while there is only one. Switching loads
 *  the other server's address, so nothing from this one stays on screen. */
function ServerSwitch(): React.ReactElement | null {
  const [info, setInfo] = useState<{ current: string; servers: ServerRow[] } | null>(null);
  useEffect(() => {
    const load = () => { getServers().then(setInfo).catch(() => {}); };
    load();
    window.addEventListener('fm-servers', load);
    return () => window.removeEventListener('fm-servers', load);
  }, []);
  const open = info?.servers.filter((s) => s.path) ?? [];
  if (!info || open.length < 2) return null;
  return (
    <div className="fm-select-wrap fm-sidebar__server"><select className="fm-select" aria-label="Media server" value={info.current}
            onChange={(e) => { window.location.href = `${open.find((s) => s.id === e.target.value)!.path}#/overview`; }}>
      {open.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
    </select></div>
  );
}

export function Sidebar({ activePath, mobileOpen, onMobileClose }: SidebarProps): React.ReactElement {
  const activeTop = '/' + activePath.split('/')[1];
  const caps = useServerCaps();
  const wn = useWhatsNew();
  const nav = NAV.filter((item) => item.id !== 'collections' || !caps || caps.includes('collections'));
  return (
    <>
      {mobileOpen && <div className="fm-sidebar__backdrop" onClick={onMobileClose} />}
      <aside className={['fm-sidebar', mobileOpen ? 'fm-sidebar--open' : ''].filter(Boolean).join(' ')}>
        <button
          type="button"
          className="fm-sidebar__brand"
          onClick={() => navigate('/overview')}
          title="Back to Overview"
        >
          <img src="/finmeta-icon.svg" alt="" className="fm-sidebar__mark" />
          <span className="fm-sidebar__name">Finmeta</span>
        </button>
        <ServerSwitch />
        <nav>
          {nav.map((item) => (
            <React.Fragment key={item.id}>
              <button
                className={['fm-navitem', item.path === activeTop ? 'fm-navitem--active' : ''].filter(Boolean).join(' ')}
                onClick={() => navigate(item.path)}
              >
                <Icon name={item.icon} size={16} className="fm-navitem__icon" />
                {item.id === 'whats-new' && wn ? (
                  <span className="fm-navitem__stack">
                    <span>{item.label} <span className="fm-navitem__ver">v{wn.current}</span></span>
                    {wn.summary && <span className="fm-navitem__sub">{wn.summary}</span>}
                  </span>
                ) : item.label}
                {item.id === 'whats-new' && wn?.dot && <span className="fm-navitem__dot" role="img" aria-label="New" />}
                {item.id === 'health' && <span className="fm-navitem__caret">{activeTop === '/health' ? '▾' : '▸'}</span>}
              </button>
              {item.id === 'health' && activeTop === '/health' && <HealthSubnav activePath={activePath} />}
            </React.Fragment>
          ))}
        </nav>
      </aside>
    </>
  );
}

export default Sidebar;
