'use client';

import { MotionConfig } from 'motion/react';
import { useEffect, useState } from 'react';
import { errorMessage } from '@/shared/api';
import { AppShell } from '@/widgets/app-shell/AppShell';
import { bootstrap } from './bootstrap';
import { useApp } from './store';

export default function AppRoot() {
  const ready = useApp((s) => s.ready);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    bootstrap().catch((err: unknown) => setError(errorMessage(err)));
  }, []);

  if (error) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-2 p-8 text-center">
        <h1 className="text-lg font-semibold">AI Command Center couldn&apos;t start</h1>
        <p className="max-w-md text-muted" data-testid="boot-error">
          {error}
        </p>
      </div>
    );
  }
  if (!ready) return <div className="flex h-full items-center justify-center text-muted">Loading your workspace…</div>;
  return (
    <MotionConfig reducedMotion="user">
      <AppShell />
    </MotionConfig>
  );
}
