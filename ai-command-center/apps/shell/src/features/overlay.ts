import { useEffect } from 'react';
import { setState } from '@/core/store';
import { host } from '@/shared/host';
import { nextFrames } from '@/shared/lib';

// Native provider views always paint above HTML. While any overlay (palette, dialog, drag)
// is open, each visible view is swapped for a snapshot image so the overlay shows on top.

let depth = 0;
let generation = 0;

async function activate(gen: number): Promise<void> {
  const snapshots = await host()
    .captureSlots()
    .catch(() => ({}));
  if (gen !== generation) return;
  setState((s) => ({ overlay: { ...s.overlay, snapshots } }));
  await nextFrames(2); // let the <img>s paint before hiding the native layers
  if (gen !== generation) return;
  host().setViewsVisible(false);
  setState((s) => ({ overlay: { ...s.overlay, viewsHidden: true } }));
}

async function deactivate(gen: number): Promise<void> {
  host().setViewsVisible(true);
  await nextFrames(2);
  if (gen !== generation) return;
  setState({ overlay: { snapshots: {}, viewsHidden: false } });
}

/** Registers an overlay; returns the function that releases it. */
export function pushOverlay(): () => void {
  depth += 1;
  if (depth === 1) void activate(++generation);
  let released = false;
  return () => {
    if (released) return;
    released = true;
    depth -= 1;
    if (depth === 0) void deactivate(++generation);
  };
}

export function useOverlay(open: boolean): void {
  useEffect(() => (open ? pushOverlay() : undefined), [open]);
}
