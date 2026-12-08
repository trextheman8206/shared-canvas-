'use client';

import { useEffect, useState } from 'react';
import { SPACE_COLORS, normalizeHttpUrl } from '@acc/contracts';
import { focusedTab, sessionLabel, setState, useApp, type DialogState } from '@/core/store';
import { createSpace } from '@/features/catalog';
import { toastError } from '@/features/toast';
import { host } from '@/shared/host';
import { cn } from '@/shared/lib';
import { Button, Input, Select } from '@/shared/ui';
import { Dialog } from './Dialog';

export function confirmAction(opts: Omit<Extract<DialogState, { kind: 'confirm' }>, 'kind'>): void {
  setState({ dialog: { kind: 'confirm', ...opts } });
}

function close(): void {
  setState({ dialog: null });
}

function OpenUrlDialog({ open }: { open: boolean }) {
  const tab = useApp((s) => focusedTab(s));
  const [value, setValue] = useState('');
  useEffect(() => {
    if (open) setValue('');
  }, [open]);
  const url = normalizeHttpUrl(value);
  const submit = async () => {
    if (!tab || !url) return;
    close();
    await host()
      .navigate(tab.id, url)
      .catch(toastError);
  };
  return (
    <Dialog
      open={open}
      onOpenChange={(o) => !o && close()}
      title="Open URL in this session"
      description={tab ? `Opens inside ${sessionLabel(tab)}, with that profile's sign-ins. Paste a magic sign-in link here.` : ''}
    >
      <form
        onSubmit={(e) => {
          e.preventDefault();
          void submit();
        }}
        className="flex gap-2"
      >
        <Input autoFocus value={value} onChange={(e) => setValue(e.target.value)} placeholder="https://…" data-testid="open-url-input" />
        <Button type="submit" variant="primary" disabled={!url}>
          Open
        </Button>
      </form>
    </Dialog>
  );
}

function NewSpaceDialog({ open }: { open: boolean }) {
  const profiles = useApp((s) => s.profiles);
  const [name, setName] = useState('');
  const [icon, setIcon] = useState('');
  const [color, setColor] = useState(SPACE_COLORS[1] ?? '#bb9af7');
  const [profileId, setProfileId] = useState('');
  useEffect(() => {
    if (open) {
      setName('');
      setIcon('');
      setProfileId(profiles.find((p) => p.isDefault)?.id ?? '');
    }
  }, [open, profiles]);
  return (
    <Dialog open={open} onOpenChange={(o) => !o && close()} title="New space" description="Spaces group tabs, pinned chats and notes by project.">
      <form
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          if (!name.trim()) return;
          close();
          void createSpace({ name, icon: icon || name.slice(0, 1).toUpperCase(), color, defaultProfileId: profileId || null });
        }}
      >
        <div className="flex gap-2">
          <Input autoFocus value={name} onChange={(e) => setName(e.target.value)} placeholder="Name, e.g. Research" />
          <Input value={icon} onChange={(e) => setIcon(e.target.value.slice(0, 2))} placeholder="Icon" className="w-16 text-center" />
        </div>
        <div className="flex items-center gap-2">
          {SPACE_COLORS.map((c) => (
            <button
              key={c}
              type="button"
              aria-label={`Color ${c}`}
              onClick={() => setColor(c)}
              className={cn('h-6 w-6 rounded-full border-2', color === c ? 'border-text' : 'border-transparent')}
              style={{ background: c }}
            />
          ))}
        </div>
        <label className="flex items-center gap-2 text-muted">
          Default profile
          <Select value={profileId} onChange={(e) => setProfileId(e.target.value)}>
            {profiles.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </Select>
        </label>
        <div className="flex justify-end gap-2">
          <Button onClick={close}>Cancel</Button>
          <Button type="submit" variant="primary" disabled={!name.trim()}>
            Create space
          </Button>
        </div>
      </form>
    </Dialog>
  );
}

function ConfirmDialog({ dialog }: { dialog: Extract<DialogState, { kind: 'confirm' }> | null }) {
  return (
    <Dialog open={!!dialog} onOpenChange={(o) => !o && close()} title={dialog?.title ?? ''} description={dialog?.body ?? ''}>
      <div className="flex justify-end gap-2">
        <Button onClick={close}>Cancel</Button>
        <Button
          autoFocus
          variant={dialog?.danger ? 'danger' : 'primary'}
          data-testid="confirm-button"
          onClick={() => {
            const fn = dialog?.onConfirm;
            close();
            void Promise.resolve(fn?.()).catch(toastError);
          }}
        >
          {dialog?.confirmLabel ?? 'OK'}
        </Button>
      </div>
    </Dialog>
  );
}

export function AppDialogs() {
  const dialog = useApp((s) => s.dialog);
  return (
    <>
      <OpenUrlDialog open={dialog?.kind === 'open-url'} />
      <NewSpaceDialog open={dialog?.kind === 'new-space'} />
      <ConfirmDialog dialog={dialog?.kind === 'confirm' ? dialog : null} />
    </>
  );
}
