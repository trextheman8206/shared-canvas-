'use client';

import * as RDialog from '@radix-ui/react-dialog';
import { motion } from 'motion/react';
import type { ReactNode } from 'react';
import { useOverlay } from '@/features/overlay';

/** Modal dialog. Registers as an overlay so native provider views get out of the way. */
export function Dialog({
  open,
  onOpenChange,
  title,
  description,
  children,
  width = 440,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  children: ReactNode;
  width?: number;
}) {
  useOverlay(open);
  return (
    <RDialog.Root open={open} onOpenChange={onOpenChange}>
      <RDialog.Portal>
        <RDialog.Overlay className="fixed inset-0 z-40 bg-black/50" />
        <RDialog.Content
          className="fixed left-1/2 top-[18%] z-50 -translate-x-1/2 rounded-xl border border-border-strong bg-panel p-4 shadow-2xl"
          style={{ width }}
          {...(description ? {} : { 'aria-describedby': undefined })}
        >
          <motion.div initial={{ opacity: 0, y: -6 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.14 }}>
            <RDialog.Title className="mb-1 text-[15px] font-semibold">{title}</RDialog.Title>
            {description ? <RDialog.Description className="mb-3 text-muted">{description}</RDialog.Description> : null}
            {children}
          </motion.div>
        </RDialog.Content>
      </RDialog.Portal>
    </RDialog.Root>
  );
}
