import type { NativeImage } from 'electron';
import fs from 'node:fs';
import path from 'node:path';

const ID_RE = /^[0-9A-HJKMNP-TV-Z]{26}$/; // ULID

/** Downscaled JPEG snapshots of provider views, served to the shell via acc-snapshot://. */
export class SnapshotStore {
  constructor(private readonly dir: string) {
    fs.mkdirSync(dir, { recursive: true });
  }

  fileFor(tabId: string): string {
    if (!ID_RE.test(tabId)) throw new Error('bad tab id');
    return path.join(this.dir, `${tabId}.jpg`);
  }

  urlFor(tabId: string, version = Date.now()): string {
    return `acc-snapshot://snap/${tabId}.jpg?v=${version}`;
  }

  /** Writes the image; returns the file path, or null for an empty capture. */
  async save(tabId: string, image: NativeImage): Promise<string | null> {
    if (image.isEmpty()) return null;
    const size = image.getSize();
    const scaled = size.width > 1280 ? image.resize({ width: 1280, quality: 'good' }) : image;
    const file = this.fileFor(tabId);
    await fs.promises.writeFile(file, scaled.toJPEG(72));
    return file;
  }

  async remove(file: string): Promise<void> {
    if (!file.startsWith(this.dir)) return;
    await fs.promises.rm(file, { force: true });
  }

  resolveRequest(urlPath: string): string | null {
    const name = path.basename(decodeURIComponent(urlPath));
    const id = name.replace(/\.jpg$/, '');
    if (!ID_RE.test(id)) return null;
    const file = path.join(this.dir, `${id}.jpg`);
    return fs.existsSync(file) ? file : null;
  }
}

/** Data URL for overlay snapshots (kept in memory, never written to disk). */
export function toOverlayDataUrl(image: NativeImage): string | null {
  if (image.isEmpty()) return null;
  const size = image.getSize();
  const scaled = size.width > 1920 ? image.resize({ width: 1920, quality: 'good' }) : image;
  return `data:image/jpeg;base64,${scaled.toJPEG(82).toString('base64')}`;
}
