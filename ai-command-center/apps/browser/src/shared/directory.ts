// AI tools you can add from the "+" bubble by typing their name. Only AI tools, and sites whose
// built-in AI is the point (Canva, Gamma, Notion AI…), so the list stays about AI.

export interface DirectoryEntry {
  name: string;
  url: string;
  /** Other names people type. */
  aka?: string[];
  kind: 'chat' | 'research' | 'create' | 'video' | 'audio' | 'code' | 'write' | 'work';
}

export const AI_DIRECTORY: DirectoryEntry[] = [
  // Chat assistants
  { name: 'Arena', url: 'https://arena.ai/', aka: ['lmarena', 'arena ai', 'chatbot arena', 'lm arena'], kind: 'chat' },
  { name: 'Meta AI', url: 'https://www.meta.ai/', aka: ['meta', 'llama'], kind: 'chat' },
  { name: 'Grok', url: 'https://grok.com/', aka: ['xai', 'x ai'], kind: 'chat' },
  { name: 'DeepSeek', url: 'https://chat.deepseek.com/', kind: 'chat' },
  { name: 'Le Chat (Mistral)', url: 'https://chat.mistral.ai/', aka: ['mistral', 'le chat'], kind: 'chat' },
  { name: 'Pi', url: 'https://pi.ai/', aka: ['inflection'], kind: 'chat' },
  { name: 'Poe', url: 'https://poe.com/', kind: 'chat' },
  { name: 'Kimi', url: 'https://www.kimi.com/', aka: ['moonshot'], kind: 'chat' },
  { name: 'Qwen Chat', url: 'https://chat.qwen.ai/', aka: ['qwen', 'tongyi'], kind: 'chat' },
  { name: 'Z.ai (GLM)', url: 'https://chat.z.ai/', aka: ['glm', 'zhipu', 'z ai'], kind: 'chat' },
  { name: 'Duck.ai', url: 'https://duck.ai/', aka: ['duckduckgo ai', 'duck ai'], kind: 'chat' },
  { name: 'Doubao', url: 'https://www.doubao.com/', kind: 'chat' },
  { name: 'T3 Chat', url: 'https://t3.chat/', aka: ['t3'], kind: 'chat' },
  { name: 'OpenRouter Chat', url: 'https://openrouter.ai/chat', aka: ['openrouter'], kind: 'chat' },
  { name: 'Manus', url: 'https://manus.im/', kind: 'chat' },
  { name: 'Genspark', url: 'https://www.genspark.ai/', kind: 'chat' },
  { name: 'Microsoft 365 Copilot', url: 'https://m365.cloud.microsoft/chat', aka: ['m365 copilot', 'office copilot'], kind: 'work' },
  // Search and research
  { name: 'You.com', url: 'https://you.com/', aka: ['you'], kind: 'research' },
  { name: 'Phind', url: 'https://www.phind.com/', kind: 'research' },
  { name: 'Kagi Assistant', url: 'https://kagi.com/assistant', aka: ['kagi'], kind: 'research' },
  { name: 'Felo', url: 'https://felo.ai/', kind: 'research' },
  { name: 'Consensus', url: 'https://consensus.app/', kind: 'research' },
  { name: 'Elicit', url: 'https://elicit.com/', kind: 'research' },
  { name: 'Wolfram|Alpha', url: 'https://www.wolframalpha.com/', aka: ['wolfram', 'wolfram alpha'], kind: 'research' },
  { name: 'Google AI Studio', url: 'https://aistudio.google.com/', aka: ['ai studio', 'aistudio'], kind: 'code' },
  // Make images, designs and slides
  { name: 'Canva', url: 'https://www.canva.com/', aka: ['canva ai', 'magic studio'], kind: 'create' },
  { name: 'Adobe Firefly', url: 'https://firefly.adobe.com/', aka: ['firefly', 'adobe'], kind: 'create' },
  { name: 'Midjourney', url: 'https://www.midjourney.com/', kind: 'create' },
  { name: 'Leonardo', url: 'https://app.leonardo.ai/', aka: ['leonardo ai'], kind: 'create' },
  { name: 'Ideogram', url: 'https://ideogram.ai/', kind: 'create' },
  { name: 'Krea', url: 'https://www.krea.ai/', kind: 'create' },
  { name: 'Recraft', url: 'https://www.recraft.ai/', kind: 'create' },
  { name: 'Microsoft Designer', url: 'https://designer.microsoft.com/', aka: ['designer'], kind: 'create' },
  { name: 'Gamma', url: 'https://gamma.app/', aka: ['gamma app'], kind: 'create' },
  { name: 'Napkin', url: 'https://www.napkin.ai/', aka: ['napkin ai'], kind: 'create' },
  // Video
  { name: 'Sora', url: 'https://sora.chatgpt.com/', kind: 'video' },
  { name: 'Runway', url: 'https://app.runwayml.com/', aka: ['runwayml'], kind: 'video' },
  { name: 'Pika', url: 'https://pika.art/', kind: 'video' },
  { name: 'Luma Dream Machine', url: 'https://dream-machine.lumalabs.ai/', aka: ['luma', 'dream machine'], kind: 'video' },
  { name: 'Kling', url: 'https://klingai.com/', aka: ['kling ai'], kind: 'video' },
  { name: 'Hailuo', url: 'https://hailuoai.video/', aka: ['minimax'], kind: 'video' },
  { name: 'HeyGen', url: 'https://app.heygen.com/', kind: 'video' },
  { name: 'Synthesia', url: 'https://www.synthesia.io/', kind: 'video' },
  { name: 'CapCut', url: 'https://www.capcut.com/', kind: 'video' },
  { name: 'Descript', url: 'https://www.descript.com/', kind: 'video' },
  // Music and voice
  { name: 'Suno', url: 'https://suno.com/', kind: 'audio' },
  { name: 'Udio', url: 'https://www.udio.com/', kind: 'audio' },
  { name: 'ElevenLabs', url: 'https://elevenlabs.io/app', aka: ['eleven labs', '11labs'], kind: 'audio' },
  // Code and apps
  { name: 'v0', url: 'https://v0.dev/', aka: ['vercel v0'], kind: 'code' },
  { name: 'Bolt', url: 'https://bolt.new/', aka: ['bolt.new'], kind: 'code' },
  { name: 'Lovable', url: 'https://lovable.dev/', kind: 'code' },
  { name: 'Replit', url: 'https://replit.com/', kind: 'code' },
  { name: 'GitHub Copilot', url: 'https://github.com/copilot', aka: ['github'], kind: 'code' },
  { name: 'Jules', url: 'https://jules.google.com/', kind: 'code' },
  { name: 'Codex', url: 'https://chatgpt.com/codex', aka: ['openai codex'], kind: 'code' },
  // Writing and work
  { name: 'Notion AI', url: 'https://www.notion.so/', aka: ['notion'], kind: 'work' },
  { name: 'Grammarly', url: 'https://app.grammarly.com/', kind: 'write' },
  { name: 'QuillBot', url: 'https://quillbot.com/', kind: 'write' },
  { name: 'DeepL', url: 'https://www.deepl.com/translator', aka: ['deepl translator'], kind: 'write' },
  { name: 'Wordtune', url: 'https://www.wordtune.com/', kind: 'write' },
  { name: 'Jasper', url: 'https://app.jasper.ai/', kind: 'write' },
  { name: 'Otter', url: 'https://otter.ai/', aka: ['otter.ai'], kind: 'work' },
  { name: 'Fireflies', url: 'https://app.fireflies.ai/', aka: ['fireflies.ai'], kind: 'work' },
  { name: 'Khanmigo', url: 'https://www.khanmigo.ai/', aka: ['khan academy'], kind: 'research' },
];

const norm = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();

/** Best matches for what you typed: exact name first, then names and other names that start with it, then contain it. */
export function searchDirectory(query: string, limit = 6): DirectoryEntry[] {
  const q = norm(query);
  if (!q) return [];
  const score = (e: DirectoryEntry): number => {
    const names = [e.name, ...(e.aka ?? [])].map(norm);
    if (names.some((n) => n === q)) return 0;
    if (names.some((n) => n.startsWith(q))) return 1;
    if (names.some((n) => n.split(' ').some((w) => w.startsWith(q)))) return 2;
    if (names.some((n) => n.includes(q))) return 3;
    return 9;
  };
  return AI_DIRECTORY.map((e) => [score(e), e] as const)
    .filter(([s]) => s < 9)
    .sort((a, b) => a[0] - b[0])
    .slice(0, limit)
    .map(([, e]) => e);
}

const PALETTE = ['#7aa2f7', '#9ece6a', '#e0af68', '#f7768e', '#bb9af7', '#7dcfff', '#ff9e64', '#2ac3de', '#c0caf5', '#73daca'];
export function colorFor(name: string): string {
  let h = 0;
  for (const c of name) h = (h * 31 + c.charCodeAt(0)) >>> 0;
  return PALETTE[h % PALETTE.length]!;
}

/** Signs on a page that it's an AI tool (for an address that isn't in the list). */
export function looksLikeAi(html: string): boolean {
  const head = html.slice(0, 200_000);
  const title = /<title[^>]*>([\s\S]*?)<\/title>/i.exec(head)?.[1] ?? '';
  const metas = [...head.matchAll(/<meta[^>]+(?:name|property)=["'](?:description|og:description|og:title|twitter:description)["'][^>]*>/gi)].map((m) => m[0]).join(' ');
  const text = `${title} ${metas}`;
  return /\b(ai|a\.i\.|artificial intelligence|gpt|llm|chatbot|assistant|copilot|machine learning|generative|generate|text-to-|image generator|agent)\b/i.test(text);
}
