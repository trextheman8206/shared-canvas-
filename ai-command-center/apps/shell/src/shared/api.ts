import type { AccBridge, InvokeArgs, InvokeChannel, InvokeRes } from '@acc/contracts';

export function bridge(): AccBridge {
  const acc = typeof window !== 'undefined' ? window.acc : undefined;
  if (!acc) throw new Error('AI Command Center must run inside its desktop app.');
  return acc;
}

/** Typed request to the Electron main process. Rejects with the main process's error message. */
export function api<K extends InvokeChannel>(channel: K, ...args: InvokeArgs<K>): Promise<InvokeRes<K>> {
  return bridge().invoke(channel, ...args);
}

export function errorMessage(err: unknown): string {
  if (err instanceof Error) return err.message.replace(/^Error invoking remote method '[^']+': (Error: )?/, '');
  return String(err);
}
