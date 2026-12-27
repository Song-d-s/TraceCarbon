import { useCallback, useEffect, useState } from 'react';

export interface RouteLocation {
  path: string;
  segments: string[];
  query: URLSearchParams;
  raw: string;
}

function parse(hash: string): RouteLocation {
  const raw = hash.replace(/^#/, '') || '/overview';
  const [pathPart, queryPart = ''] = raw.split('?');
  const path = pathPart.startsWith('/') ? pathPart : `/${pathPart}`;
  const segments = path.split('/').filter(Boolean).map(decodeURIComponent);
  return { path, segments, query: new URLSearchParams(queryPart), raw };
}

export function useHashLocation(): { location: RouteLocation; navigate: (to: string) => void } {
  const [location, setLocation] = useState<RouteLocation>(() => parse(window.location.hash));

  useEffect(() => {
    const onChange = () => setLocation(parse(window.location.hash));
    window.addEventListener('hashchange', onChange);
    return () => window.removeEventListener('hashchange', onChange);
  }, []);

  const navigate = useCallback((to: string) => {
    const target = to.startsWith('#') ? to : `#${to.startsWith('/') ? to : `/${to}`}`;
    if (window.location.hash === target) {
      setLocation(parse(target));
    } else {
      window.location.hash = target;
    }
  }, []);

  return { location, navigate };
}

export function hrefFor(path: string, query?: Record<string, string | number | null | undefined>): string {
  const params = new URLSearchParams();
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value !== null && value !== undefined && value !== '') params.set(key, String(value));
    }
  }
  const qs = params.toString();
  return `#${path}${qs ? `?${qs}` : ''}`;
}
