import { useEffect, useState } from 'react';
import { getAuthStatus } from '../api';

// First-run / 401 gating for the app shell.
export function useAuthGate(onReady: () => void): {
  unauthed: boolean;
  setUnauthed: (v: boolean) => void;
} {
  const [unauthed, setUnauthed] = useState(false);

  useEffect(() => {
    getAuthStatus()
      .then((d) => {
        if (d.auth_enabled && !d.has_password) setUnauthed(true);
        else onReady();
      })
      .catch(() => onReady());
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return { unauthed, setUnauthed };
}
