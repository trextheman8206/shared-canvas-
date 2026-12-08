import { describe, expect, it } from 'vitest';
import {
  BUILTIN_PROVIDERS,
  INVOKE_CHANNELS,
  chatKey,
  deriveStageState,
  detectChallenge,
  evaluateFraming,
  formatShortcut,
  isLoopbackUrl,
  matchShortcut,
  normalizeHttpUrl,
  parseFrameAncestors,
  parseVariables,
  renderTemplate,
  resolveEmbedMode,
  sameSite,
  type StageInputs,
} from './index';

const key = (code: string, mods: Partial<{ ctrl: boolean; shift: boolean; alt: boolean; meta: boolean }> = {}) => ({
  code,
  ctrl: false,
  shift: false,
  alt: false,
  meta: false,
  ...mods,
});

describe('shortcuts', () => {
  it('maps Mod to Ctrl on Windows and Cmd on macOS', () => {
    expect(matchShortcut(key('KeyK', { ctrl: true }), 'win32')).toBe('palette.open');
    expect(matchShortcut(key('KeyK', { meta: true }), 'darwin')).toBe('palette.open');
    expect(matchShortcut(key('KeyK', { meta: true }), 'win32')).toBeNull();
  });
  it('requires exact modifiers', () => {
    expect(matchShortcut(key('KeyK', { ctrl: true, shift: true }), 'win32')).toBe('palette.openAlways');
    expect(matchShortcut(key('KeyK', { ctrl: true, alt: true }), 'win32')).toBeNull();
    expect(matchShortcut(key('KeyK'), 'win32')).toBeNull();
  });
  it('uses physical keys and platform-specific tab switching', () => {
    expect(matchShortcut(key('Digit3', { alt: true }), 'win32')).toBe('tab.goto.3');
    expect(matchShortcut(key('Digit3', { meta: true }), 'darwin')).toBe('tab.goto.3');
    expect(matchShortcut(key('Backslash', { ctrl: true }), 'linux')).toBe('split.toggle');
    expect(matchShortcut(key('F5'), 'win32')).toBe('nav.reload');
  });
  it('keeps composer shortcuts out of the global scope', () => {
    expect(matchShortcut(key('Enter', { ctrl: true }), 'win32', 'global')).toBeNull();
    expect(matchShortcut(key('Enter', { ctrl: true }), 'win32', 'composer')).toBe('composer.dispatch');
  });
  it('formats labels', () => {
    expect(formatShortcut('palette.openAlways', 'win32')).toBe('Ctrl+Shift+K');
    expect(formatShortcut('split.toggle', 'win32')).toBe('Ctrl+\\');
    expect(formatShortcut('palette.open', 'darwin')).toBe('⌘K');
  });
});

describe('url helpers', () => {
  it('normalizes chat keys', () => {
    expect(chatKey('https://Claude.ai/chat/abc/?x=1#h')).toBe('https://claude.ai/chat/abc');
  });
  it('detects loopback hosts', () => {
    expect(isLoopbackUrl('http://localhost:3000')).toBe(true);
    expect(isLoopbackUrl('http://127.0.0.1:8080/x')).toBe(true);
    expect(isLoopbackUrl('http://[::1]:11434')).toBe(true);
    expect(isLoopbackUrl('https://claude.ai')).toBe(false);
  });
  it('adds a scheme sensibly', () => {
    expect(normalizeHttpUrl('claude.ai/new')).toBe('https://claude.ai/new');
    expect(normalizeHttpUrl('localhost:3000')).toBe('http://localhost:3000/');
    expect(normalizeHttpUrl('javascript:alert(1)')).toBeNull();
    expect(normalizeHttpUrl('file:///c:/x')).toBeNull();
  });
  it('compares sites', () => {
    expect(sameSite('https://www.perplexity.ai/x', 'https://perplexity.ai')).toBe(true);
    expect(sameSite('https://accounts.google.com', 'https://gemini.google.com')).toBe(true);
    expect(sameSite('https://claude.ai', 'https://openai.com')).toBe(false);
  });
});

describe('templates', () => {
  it('parses variables in order with defaults', () => {
    const vars = parseVariables('Hi {{name}}, write {{words|200}} words about {{ topic }} for {{name}}. {{code}}');
    expect(vars.map((v) => v.name)).toEqual(['name', 'words', 'topic', 'code']);
    expect(vars[1]?.defaultValue).toBe('200');
    expect(vars[3]?.multiline).toBe(true);
  });
  it('renders values, falls back to defaults and reports missing', () => {
    const r = renderTemplate('Hello {{name|world}} about {{topic}}', {});
    expect(r.text).toBe('Hello world about ');
    expect(r.missing).toEqual(['topic']);
    expect(renderTemplate('Hello {{name|world}}', { name: 'Ada' }).text).toBe('Hello Ada');
  });
});

describe('preflight classification', () => {
  const target = 'https://ai.example.com/chat';
  it('parses frame-ancestors from multiple policies', () => {
    expect(parseFrameAncestors(["default-src 'self'; frame-ancestors 'self' https://a.com", 'frame-ancestors *'])).toEqual([
      ["'self'", 'https://a.com'],
      ['*'],
    ]);
    expect(parseFrameAncestors(["script-src 'self'"])).toEqual([]);
  });
  it('X-Frame-Options blocks third parties', () => {
    expect(evaluateFraming({ xFrameOptions: 'DENY', csp: [], embedderOrigin: null, targetUrl: target }).frameable).toBe(false);
    expect(evaluateFraming({ xFrameOptions: 'SAMEORIGIN', csp: [], embedderOrigin: 'http://localhost:3000', targetUrl: target }).frameable).toBe(false);
    expect(evaluateFraming({ xFrameOptions: null, csp: [], embedderOrigin: null, targetUrl: target }).frameable).toBe(true);
  });
  it('CSP frame-ancestors overrides X-Frame-Options and every policy must allow', () => {
    const embedder = 'http://localhost:3000';
    expect(
      evaluateFraming({ xFrameOptions: 'DENY', csp: ['frame-ancestors http://localhost:3000'], embedderOrigin: embedder, targetUrl: target })
        .frameable,
    ).toBe(true);
    expect(
      evaluateFraming({ xFrameOptions: null, csp: ['frame-ancestors *', "frame-ancestors 'self'"], embedderOrigin: embedder, targetUrl: target })
        .frameable,
    ).toBe(false);
    expect(evaluateFraming({ xFrameOptions: null, csp: ["frame-ancestors 'none'"], embedderOrigin: null, targetUrl: target }).frameable).toBe(false);
    // Scheme-less sources match the protected page's scheme (https here), so an http embedder doesn't match.
    expect(evaluateFraming({ xFrameOptions: null, csp: ['frame-ancestors *.localhost:*'], embedderOrigin: 'https://app.localhost:5000', targetUrl: target }).frameable).toBe(true);
    expect(evaluateFraming({ xFrameOptions: null, csp: ['frame-ancestors *.localhost:*'], embedderOrigin: 'http://app.localhost:5000', targetUrl: target }).frameable).toBe(false);
  });
  it('flags bot challenges as inconclusive', () => {
    const h = (m: Record<string, string>) => (n: string) => m[n] ?? null;
    expect(detectChallenge(403, h({ 'cf-mitigated': 'challenge' }))).toBe(true);
    expect(detectChallenge(503, h({ server: 'cloudflare' }))).toBe(true);
    expect(detectChallenge(200, h({ server: 'cloudflare' }))).toBe(false);
  });
});

describe('fallback engine', () => {
  const base: StageInputs = {
    embedMode: 'native',
    lifecycle: 'active',
    authBlockedUrl: null,
    crashedReason: null,
    loadError: null,
    snapshotUrl: null,
  };
  it('resolves exactly one state with the right priority', () => {
    expect(deriveStageState(base).kind).toBe('live');
    expect(deriveStageState({ ...base, lifecycle: 'none' }).kind).toBe('loading');
    expect(deriveStageState({ ...base, lifecycle: 'hibernated', snapshotUrl: 's' })).toEqual({ kind: 'hibernated', snapshotUrl: 's' });
    expect(deriveStageState({ ...base, crashedReason: 'oom', authBlockedUrl: 'https://accounts.google.com/x' }).kind).toBe('auth-blocked');
    expect(deriveStageState({ ...base, embedMode: 'external', crashedReason: 'oom' }).kind).toBe('external');
    const failed = deriveStageState({ ...base, loadError: { code: -102, description: 'ERR_CONNECTION_REFUSED', url: 'http://localhost:3000/', retryInMs: 2000 } });
    expect(failed).toMatchObject({ kind: 'load-failed', isLoopback: true, retryInMs: 2000 });
  });
  it('desktop hosts embed natively; web hosts need a frameable preflight', () => {
    const provider = { capabilities: BUILTIN_PROVIDERS[2]!.capabilities, capabilityOverride: null, lastPreflight: null };
    expect(resolveEmbedMode({ nativeTopLevel: true }, provider).mode).toBe('native');
    expect(resolveEmbedMode({ nativeTopLevel: false }, provider)).toEqual({ mode: 'external', reason: 'not-frameable' });
    expect(resolveEmbedMode({ nativeTopLevel: true }, { ...provider, capabilityOverride: { embedMode: 'external' } }).mode).toBe('external');
  });
});

describe('catalog & channels', () => {
  it('ships the eight built-in providers with unique slugs', () => {
    expect(BUILTIN_PROVIDERS).toHaveLength(8);
    expect(new Set(BUILTIN_PROVIDERS.map((p) => p.slug)).size).toBe(8);
    for (const p of BUILTIN_PROVIDERS) expect(normalizeHttpUrl(p.homeUrl)).not.toBeNull();
  });
  it('lists every invoke channel for the preload allowlist', () => {
    expect(INVOKE_CHANNELS).toContain('view.insertText');
    expect(new Set(INVOKE_CHANNELS).size).toBe(INVOKE_CHANNELS.length);
  });
});
