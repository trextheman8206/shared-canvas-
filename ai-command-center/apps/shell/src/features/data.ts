import { getState, setState } from '@/core/store';
import { reloadData } from '@/core/bootstrap';
import { api } from '@/shared/api';
import { showToast, toastError } from './toast';

// Export, import, backup and restore. File and folder paths are picked in system dialogs owned
// by the main process; the UI never handles them.

export async function exportData(format: 'json' | 'markdown'): Promise<void> {
  try {
    const res = await api('data.export', { format });
    if (!res) return;
    showToast(format === 'json' ? `Exported to ${res.path}` : `Exported ${res.files} files to ${res.path}`, 'ok', 6000);
  } catch (err) {
    toastError(err);
  }
}

export async function importData(): Promise<void> {
  try {
    const res = await api('data.import');
    if (!res) return;
    await reloadData();
    showToast(`Imported: ${res.added} added, ${res.updated} updated, ${res.skipped} unchanged or skipped.`, 'ok', 6000);
  } catch (err) {
    toastError(err);
  }
}

export async function backupNow(): Promise<void> {
  try {
    const res = await api('data.backup');
    if (!res) return;
    setState({ settings: await api('settings.update', {}) }); // picks up the folder and time just saved
    showToast(`Backed up to ${res.path}`, 'ok', 6000);
  } catch (err) {
    toastError(err);
  }
}

export async function chooseBackupDir(): Promise<void> {
  try {
    const settings = await api('data.chooseBackupDir');
    if (settings) setState({ settings });
  } catch (err) {
    toastError(err);
  }
}

/** Picks a backup, shows what's in it, and restores only after the user confirms. */
export async function restoreFromBackup(): Promise<void> {
  try {
    const info = await api('data.inspectBackup');
    if (!info) return;
    const when = new Date(info.modifiedAt).toLocaleString();
    const c = info.counts;
    setState({
      dialog: {
        kind: 'confirm',
        title: `Restore "${info.fileName}"?`,
        body: `From ${when}: ${c.tabs} open tab(s), ${c.notes} note(s), ${c.clips} clip(s), ${c.templates} prompt template(s). Everything you have now is replaced, and the app restarts. A safety copy of your current data is saved in the app's data folder first. Sign-ins aren't affected.`,
        confirmLabel: 'Replace and restart',
        danger: true,
        onConfirm: async () => {
          showToast('Restoring… the app will restart.');
          await api('data.restore', { token: info.token });
        },
      },
    });
  } catch (err) {
    toastError(err);
  }
}

export async function clearSnapshots(): Promise<void> {
  try {
    const { removed } = await api('data.clearSnapshots');
    setState((s) => ({
      runtime: Object.fromEntries(Object.entries(s.runtime).map(([id, rt]) => [id, { ...rt, snapshotUrl: null }])),
      tabs: Object.fromEntries(Object.entries(s.tabs).map(([id, t]) => [id, { ...t, snapshotPath: null }])),
    }));
    showToast(removed ? `Deleted ${removed} snapshot(s).` : 'There were no snapshots.', 'ok');
  } catch (err) {
    toastError(err);
  }
}

export function lastBackupLabel(): string {
  const at = getState().settings.backup.lastBackupAt;
  return at ? new Date(at).toLocaleString() : 'never';
}
