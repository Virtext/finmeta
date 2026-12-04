import React, { useCallback, useEffect, useRef, useState } from 'react';
import { IconButton } from '../ui';
import { Alert, getAlerts, markAlertsRead } from '../api';
import { navigate } from './router';

// Alert timestamps are UTC, "YYYY-MM-DDTHH:MM:SSZ".
function ago(ts: string): string {
  const s = Math.max(0, (Date.now() - Date.parse(ts)) / 1000);
  if (Number.isNaN(s)) return '';
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

export function AlertBell(): React.ReactElement {
  const [unread, setUnread] = useState(0);
  const [items, setItems] = useState<Alert[]>([]);
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);

  // A failed poll (network, 401) keeps the last value -- never throws or toasts.
  const poll = useCallback(() => {
    getAlerts().then((r) => { setUnread(r.unread); setItems(r.items); }).catch(() => {});
  }, []);

  useEffect(() => {
    poll();
    const t = window.setInterval(poll, 60_000);
    window.addEventListener('focus', poll);
    return () => { window.clearInterval(t); window.removeEventListener('focus', poll); };
  }, [poll]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    const onDown = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onDown);
    return () => { document.removeEventListener('keydown', onKey); document.removeEventListener('mousedown', onDown); };
  }, [open]);

  const openAlert = (a: Alert) => {
    setOpen(false);
    markAlertsRead([a.id]).then(poll).catch(() => {});
    if (a.link) navigate(a.link.replace(/^#/, '') || '/overview');
  };
  const markAll = () => { markAlertsRead().then(poll).catch(() => {}); };

  return (
    <div className="fm-bell" ref={box}>
      <IconButton
        icon="bell"
        label={unread > 0 ? `Notifications, ${unread} unread` : 'Notifications'}
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      />
      {unread > 0 && <span className="fm-bell__count" aria-hidden="true">{unread > 99 ? '99+' : unread}</span>}
      {open && (
        <div className="fm-bell__menu" role="region" aria-label="Notifications">
          <div className="fm-bell__head">
            <span>Notifications</span>
            <button type="button" className="fm-bell__link" disabled={unread === 0} onClick={markAll}>Mark all read</button>
          </div>
          {items.length === 0 && <div className="fm-bell__empty">Nothing to report.</div>}
          {items.map((a) => (
            <button key={a.id} type="button" className={['fm-bell__row', a.read ? '' : 'fm-bell__row--unread'].filter(Boolean).join(' ')} onClick={() => openAlert(a)}>
              <span className="fm-bell__title">{a.title}{a.count > 1 && <span className="fm-bell__n"> ×{a.count}</span>}</span>
              <span className="fm-bell__time">{ago(a.last_at)}</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export default AlertBell;
