'use client';

import { useLayoutEffect, useRef } from 'react';
import type { ID, Rect, SlotId } from '@acc/contracts';
import { useApp } from '@/core/store';
import { toastError } from '@/features/toast';
import { host } from '@/shared/host';

/**
 * A placeholder whose rectangle the native provider view is laid over. Underneath, it shows
 * the overlay snapshot (while a palette/dialog is open), the last snapshot, or a skeleton,
 * so there's never a white flash.
 */
export function ViewSlot({ slot, tabId, snapshotUrl }: { slot: SlotId; tabId: ID; snapshotUrl: string | null }) {
  const ref = useRef<HTMLDivElement>(null);
  const overlaySnapshot = useApp((s) => s.overlay.snapshots[slot]);

  // Leaving the DOM releases the slot (the view moves to the background).
  useLayoutEffect(() => () => host().clearSlot(slot), [slot]);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const measure = (): Rect => {
      const r = el.getBoundingClientRect();
      return { x: r.left, y: r.top, width: r.width, height: r.height };
    };
    host()
      .showInSlot(tabId, slot, measure())
      .catch(toastError);
    // Coalesce to one update per frame. Chromium may not run animation frames for a hidden or
    // fully covered window, so a short timer runs the update if no frame comes.
    let frame = 0;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let pending = false;
    const flush = () => {
      if (!pending) return;
      pending = false;
      cancelAnimationFrame(frame);
      clearTimeout(timer);
      host().setSlotBounds(slot, measure());
    };
    const push = () => {
      if (pending) return;
      pending = true;
      frame = requestAnimationFrame(flush);
      timer = setTimeout(flush, 50);
    };
    const ro = new ResizeObserver(push);
    ro.observe(el);
    window.addEventListener('resize', push);
    return () => {
      ro.disconnect();
      window.removeEventListener('resize', push);
      pending = false;
      cancelAnimationFrame(frame);
      clearTimeout(timer);
    };
  }, [tabId, slot]);

  const image = overlaySnapshot ?? snapshotUrl;
  return (
    <div ref={ref} data-testid={`slot-${slot}`} data-tab-id={tabId} className="absolute inset-0 overflow-hidden bg-bg">
      {image ? (
        <img
          src={image}
          alt=""
          className={overlaySnapshot ? 'h-full w-full object-cover object-left-top' : 'h-full w-full object-cover object-left-top opacity-40'}
        />
      ) : (
        <div className="flex h-full flex-col gap-3 p-10 opacity-60">
          <div className="h-4 w-1/3 animate-pulse rounded bg-panel-3" />
          <div className="h-4 w-2/3 animate-pulse rounded bg-panel-3" />
          <div className="h-4 w-1/2 animate-pulse rounded bg-panel-3" />
        </div>
      )}
    </div>
  );
}
