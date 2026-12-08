import type { AccBridge } from '@acc/contracts';

declare global {
  interface Window {
    /** Exposed by the Electron preload. Absent when the shell is opened in a normal browser. */
    acc?: AccBridge;
  }
}

export {};
