import { contextBridge, ipcRenderer } from 'electron';
import {
  EVENT_CHANNELS,
  INVOKE_CHANNELS,
  SEND_CHANNELS,
  type AccBridge,
  type IpcResult,
  type Platform,
} from '@acc/contracts';

// The only bridge between the shell UI and main. Provider views get no preload at all.

const invokeAllowed = new Set<string>(INVOKE_CHANNELS);
const sendAllowed = new Set<string>(SEND_CHANNELS);
const eventAllowed = new Set<string>(EVENT_CHANNELS);

class BridgeError extends Error {
  constructor(
    public readonly code: string,
    message: string,
  ) {
    super(message);
    this.name = 'AccError';
  }
}

const bridge: AccBridge = {
  platform: (process.platform === 'darwin' ? 'darwin' : process.platform === 'win32' ? 'win32' : 'linux') as Platform,
  async invoke(channel, ...args) {
    if (!invokeAllowed.has(channel)) throw new BridgeError('FORBIDDEN', `Unknown channel ${channel}`);
    const res = (await ipcRenderer.invoke(channel, args[0])) as IpcResult<never>;
    if (!res.ok) throw new BridgeError(res.error.code, res.error.message);
    return res.data;
  },
  send(channel, payload) {
    if (sendAllowed.has(channel)) ipcRenderer.send(channel, payload);
  },
  on(channel, listener) {
    if (!eventAllowed.has(channel)) return () => undefined;
    const handler = (_e: Electron.IpcRendererEvent, payload: unknown) => listener(payload as never);
    ipcRenderer.on(channel, handler);
    return () => {
      ipcRenderer.removeListener(channel, handler);
    };
  },
};

contextBridge.exposeInMainWorld('acc', Object.freeze(bridge));
