'use client';

import { useState } from 'react';
import type { Provider } from '@acc/contracts';
import { cn } from '@/shared/lib';

/**
 * Identifies a provider by the favicon its own site reports at runtime (or a letter tile).
 * No provider logos are bundled with the app.
 */
export function ProviderIcon({
  provider,
  faviconUrl,
  size = 16,
  className,
}: {
  provider: Pick<Provider, 'name' | 'color' | 'iconDataUrl'> | undefined;
  faviconUrl?: string | null;
  size?: number;
  className?: string;
}) {
  const [broken, setBroken] = useState(false);
  const src = faviconUrl ?? provider?.iconDataUrl ?? null;
  if (src && !broken) {
    return (
      <img
        src={src}
        alt=""
        width={size}
        height={size}
        className={cn('shrink-0 rounded-sm object-contain', className)}
        onError={() => setBroken(true)}
      />
    );
  }
  return (
    <span
      className={cn('inline-flex shrink-0 items-center justify-center rounded-[4px] font-semibold text-[#0b1020]', className)}
      style={{ width: size, height: size, background: provider?.color ?? '#666', fontSize: Math.round(size * 0.62) }}
      aria-hidden
    >
      {(provider?.name ?? '?').slice(0, 1).toUpperCase()}
    </span>
  );
}

export function ProfileDot({ color, className }: { color: string | undefined; className?: string }) {
  return <span className={cn('inline-block h-2 w-2 shrink-0 rounded-full', className)} style={{ background: color ?? '#666' }} />;
}
