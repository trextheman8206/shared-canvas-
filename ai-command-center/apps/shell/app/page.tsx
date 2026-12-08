'use client';

import dynamic from 'next/dynamic';

// The shell is client-only: it talks to Electron through window.acc, which doesn't exist at build time.
const AppRoot = dynamic(() => import('@/core/AppRoot'), {
  ssr: false,
  loading: () => <div className="flex h-full items-center justify-center text-muted">Starting…</div>,
});

export default function Page() {
  return <AppRoot />;
}
