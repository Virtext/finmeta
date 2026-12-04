import React, { useEffect, useState } from 'react';
import { Card, CardBody, CardHeader, PageHeader } from '../ui';
import { getWhatsNew, WhatsNewVersion } from '../api';

export const SEEN_KEY = 'finmeta-whats-new-seen';
export const SEEN_EVENT = 'finmeta-whats-new-seen';

export function readSeen(): string | null {
  try { return localStorage.getItem(SEEN_KEY); } catch { return null; }
}

const ORDER = ['New', 'Improved', 'Fixed'];
const sectionNames = (v: WhatsNewVersion) => {
  const k = Object.keys(v.sections);
  return [...ORDER.filter((n) => k.includes(n)), ...k.filter((n) => !ORDER.includes(n))];
};

// Tiny **bold** / `code` tokenizer: React elements only, never raw HTML.
function inline(text: string): React.ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*|`[^`]+`)/).map((t, i) =>
    t.startsWith('**') && t.endsWith('**') && t.length > 4 ? <strong key={i}>{t.slice(2, -2)}</strong>
      : t.startsWith('`') && t.endsWith('`') && t.length > 2 ? <code key={i}>{t.slice(1, -1)}</code>
      : t);
}

export function WhatsNewPage(): React.ReactElement {
  const [data, setData] = useState<{ current: string; versions: WhatsNewVersion[] } | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    getWhatsNew().then((r) => {
      setData(r);
      try { localStorage.setItem(SEEN_KEY, r.current); } catch { /* ignore */ }
      window.dispatchEvent(new Event(SEEN_EVENT)); // lets the sidebar dot clear without a reload
    }).catch(() => setFailed(true));
  }, []);

  return (
    <>
      <PageHeader title="What's new" description={data ? `You are running v${data.current}.` : undefined} />
      {failed && <p>Could not load the release notes.</p>}
      {data && data.versions.length === 0 && <p>No release notes are available for this install.</p>}
      {data?.versions.map((v) => (
        <Card key={v.version} style={{ marginBottom: 16 }}>
          <CardHeader title={`v${v.version}`} action={<span className="fm-whatsnew__date">{v.date}</span>} />
          <CardBody>
            {sectionNames(v).map((name) => (
              <div key={name} style={{ marginBottom: 10 }}>
                <strong>{name}</strong>
                <ul style={{ margin: '4px 0 0', paddingLeft: 20 }}>
                  {v.sections[name].map((line, i) => <li key={i} className={line.startsWith('\u21b3 ') ? 'fm-whatsnew__sub' : undefined}>{inline(line)}</li>)}
                </ul>
              </div>
            ))}
          </CardBody>
        </Card>
      ))}
    </>
  );
}

export default WhatsNewPage;
