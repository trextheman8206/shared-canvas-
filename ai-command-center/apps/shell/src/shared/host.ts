import type {
  AccBridge,
  HistoryAction,
  HostCapabilities,
  ID,
  InsertMode,
  InsertResult,
  IViewHostAdapter,
  PreflightResult,
  Rect,
  SlotId,
  ViewEvent,
  ViewLifecycle,
  ViewSpec,
  ZoomAction,
} from '@acc/contracts';
import { bridge } from './api';

/** Renderer side of the Electron runtime: a thin wrapper over the preload bridge. */
export class ElectronViewHost implements IViewHostAdapter {
  readonly capabilities: HostCapabilities = {
    runtime: 'electron',
    renderMode: 'native-overlay',
    nativeTopLevel: true,
    sessionPartitions: true,
    snapshots: true,
    textInsertion: true,
    memoryMetrics: true,
    preflight: 'main-process',
  };

  constructor(private readonly acc: AccBridge) {}

  ensureView(spec: ViewSpec): Promise<void> {
    return this.acc.invoke('view.ensure', spec);
  }
  showInSlot(tabId: ID, slot: SlotId, bounds: Rect): Promise<void> {
    return this.acc.invoke('view.show', { tabId, slot, bounds });
  }
  setSlotBounds(slot: SlotId, bounds: Rect): void {
    this.acc.send('view.bounds', { slot, bounds });
  }
  clearSlot(slot: SlotId): void {
    this.acc.send('view.clearSlot', { slot });
  }
  setLifecycle(tabId: ID, state: Exclude<ViewLifecycle, 'active'>): Promise<void> {
    return this.acc.invoke('view.lifecycle', { tabId, state });
  }
  navigate(tabId: ID, url: string): Promise<void> {
    return this.acc.invoke('view.navigate', { tabId, url });
  }
  history(tabId: ID, action: HistoryAction): void {
    this.acc.send('view.history', { tabId, action });
  }
  zoom(tabId: ID, action: ZoomAction): void {
    this.acc.send('view.zoom', { tabId, action });
  }
  focus(tabId: ID): void {
    this.acc.send('view.focus', { tabId });
  }
  insertText(tabId: ID, text: string, mode?: InsertMode): Promise<InsertResult> {
    return this.acc.invoke('view.insertText', mode ? { tabId, text, mode } : { tabId, text });
  }
  captureSlots(): Promise<Partial<Record<SlotId, string | null>>> {
    return this.acc.invoke('view.captureSlots');
  }
  setViewsVisible(visible: boolean): void {
    this.acc.send('view.setVisible', { visible });
  }
  openManagedWindow(tabId: ID): Promise<void> {
    return this.acc.invoke('view.popout', { tabId });
  }
  openExternal(url: string): Promise<void> {
    return this.acc.invoke('shell.openExternal', { url });
  }
  resolveAuthBlock(tabId: ID): Promise<void> {
    return this.acc.invoke('view.resolveAuth', { tabId });
  }
  preflight(url: string): Promise<PreflightResult> {
    return this.acc.invoke('preflight.run', { url });
  }
  on(listener: (e: ViewEvent) => void): () => void {
    return this.acc.on('view.event', listener);
  }
}

let instance: IViewHostAdapter | null = null;

/** The runtime adapter. Phase 2 adds an iframe host for the web build behind the same interface. */
export function host(): IViewHostAdapter {
  instance ??= new ElectronViewHost(bridge());
  return instance;
}
