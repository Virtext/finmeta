import { useEffect, useState } from 'react';
import { getConfig } from './api';

const NAMES: Record<string, string> = { jellyfin: 'Jellyfin', emby: 'Emby', silo: 'Silo' };

/** The configured media server: what it can do (null = not known yet, show all) and its name. */
export interface ServerInfo { caps: string[] | null; name: string }

let info: ServerInfo = { caps: null, name: 'Jellyfin' };
let loading: Promise<void> | null = null;
const subscribers = new Set<(i: ServerInfo) => void>();

/** Re-read the server from GET /api/config (Settings calls this after the type changes). */
export function refreshServerInfo(): Promise<void> {
  loading = getConfig().then((d) => {
    info = { caps: d.server_capabilities ?? null, name: NAMES[d.parsed?.server?.type] ?? 'Jellyfin' };
    subscribers.forEach((f) => f(info));
  }).catch(() => {});
  return loading;
}

/** Swap "Jellyfin" in a display text for the configured server's name. Pages using it call
 *  useServerInfo() so they re-render once the name is known. */
export const srv = (text: string): string =>
  info.name === 'Jellyfin' ? text : text.replace(/Jellyfin/g, info.name);

export function useServerInfo(): ServerInfo {
  const [current, setCurrent] = useState(info);
  useEffect(() => {
    subscribers.add(setCurrent);
    if (!loading) void refreshServerInfo(); else setCurrent(info);
    return () => { subscribers.delete(setCurrent); };
  }, []);
  return current;
}

export const useServerCaps = (): string[] | null => useServerInfo().caps;
