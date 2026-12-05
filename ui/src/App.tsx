import React, { useEffect, useState } from 'react';
import ModernApp from './shell/ModernApp';
import { getAuthStatus } from './api';

// Fase C: FINMETA_AUTH=off must never go unnoticed -- shown above the shell.
function AuthOffBanner(): React.ReactElement | null {
  const [off, setOff] = useState(false);
  useEffect(() => { getAuthStatus().then((s) => setOff(!s.auth_enabled)).catch(() => {}); }, []);
  if (!off) return null;
  return (
    <div role="alert" style={{ background: 'var(--danger)', color: '#fff', padding: '6px 16px',
                               fontWeight: 600, textAlign: 'center' }}>
      Authentication is disabled (FINMETA_AUTH=off) — anyone who can reach this page has full
      admin access. Only use this for local development.
    </div>
  );
}

// Operator decision 2026-12-05: the classic interface was removed; modern is the only shell.
export default function App(): React.ReactElement {
  return (
    <>
      <AuthOffBanner />
      <ModernApp />
    </>
  );
}
