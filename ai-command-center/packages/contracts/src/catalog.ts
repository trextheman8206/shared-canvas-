import type { ProviderCapabilities } from './domain';

// Built-in providers. Capability flags are curated; anything marked "pending S1/S2" in the
// Stage 1 doc starts conservative and is confirmed by the spikes.

export const COMMON_AUTH_POPUP_HOSTS: readonly string[] = [
  'accounts.google.com',
  'login.microsoftonline.com',
  'login.live.com',
  'appleid.apple.com',
  'github.com',
];

/** Google's "This browser or app may not be secure" refusal lands on a /rejected sign-in page. */
const GOOGLE_REFUSAL = '^https://accounts\\.google\\.com/.*/(rejected|disallowed)';

export function defaultCapabilities(overrides: Partial<ProviderCapabilities> = {}): ProviderCapabilities {
  return {
    embedMode: 'native',
    authRestricted: null,
    authPopupHosts: [...COMMON_AUTH_POPUP_HOSTS],
    authBlockedPatterns: [GOOGLE_REFUSAL],
    chatUrlPattern: null,
    promptUrlTemplate: null,
    dispatchMode: 'paste',
    multiSession: true,
    ...overrides,
  };
}

export interface BuiltinProviderSeed {
  slug: string;
  name: string;
  homeUrl: string;
  color: string;
  capabilities: ProviderCapabilities;
}

export const BUILTIN_PROVIDERS: readonly BuiltinProviderSeed[] = [
  {
    slug: 'gemini',
    name: 'Gemini',
    homeUrl: 'https://gemini.google.com/app',
    color: '#4c8df6',
    // Opens inside the app like every other AI. Google may still refuse its sign-in here; the
    // refusal card then offers other ways (a browser window only if the user picks it).
    capabilities: defaultCapabilities({
      authRestricted: 'google-embedded-signin',
      chatUrlPattern: '^https://gemini\\.google\\.com/app/([0-9a-f]+)',
    }),
  },
  {
    slug: 'copilot',
    name: 'Microsoft Copilot',
    homeUrl: 'https://copilot.microsoft.com/',
    color: '#2f9e8f',
    capabilities: defaultCapabilities({ chatUrlPattern: '^https://copilot\\.microsoft\\.com/chats/([\\w-]+)' }),
  },
  {
    slug: 'claude',
    name: 'Claude',
    homeUrl: 'https://claude.ai/new',
    color: '#d97757',
    capabilities: defaultCapabilities({ chatUrlPattern: '^https://claude\\.ai/chat/([\\w-]+)' }),
  },
  {
    slug: 'venice',
    name: 'Venice AI',
    homeUrl: 'https://venice.ai/chat',
    color: '#c9473a',
    capabilities: defaultCapabilities(),
  },
  {
    slug: 'huggingchat',
    name: 'HuggingChat',
    homeUrl: 'https://huggingface.co/chat/',
    color: '#f2b53a',
    capabilities: defaultCapabilities({ chatUrlPattern: '^https://huggingface\\.co/chat/conversation/([\\w-]+)' }),
  },
  {
    slug: 'perplexity',
    name: 'Perplexity',
    homeUrl: 'https://www.perplexity.ai/',
    color: '#20b8cd',
    capabilities: defaultCapabilities({ chatUrlPattern: '^https://www\\.perplexity\\.ai/search/([\\w.-]+)' }),
  },
  {
    // Chai is mainly a mobile app and its web chat is unverified (pending S1), so it starts as
    // a launcher card pointing at the company site.
    slug: 'chai',
    name: 'Chai',
    homeUrl: 'https://www.chai-research.com/',
    color: '#e8a33d',
    capabilities: defaultCapabilities({ embedMode: 'external' }),
  },
  {
    slug: 'characterai',
    name: 'Character.AI',
    homeUrl: 'https://character.ai/',
    color: '#7c8cf8',
    capabilities: defaultCapabilities({ chatUrlPattern: '^https://character\\.ai/chat/([\\w-]+)' }),
  },
];

export const PROFILE_COLORS: readonly string[] = ['#7aa2f7', '#9ece6a', '#e0af68', '#f7768e', '#bb9af7', '#7dcfff'];
export const SPACE_COLORS: readonly string[] = ['#7aa2f7', '#bb9af7', '#9ece6a', '#e0af68', '#f7768e', '#7dcfff'];
