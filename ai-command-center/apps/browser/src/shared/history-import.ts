import { strFromU8, unzipSync } from 'fflate';
import { ulid } from 'ulid';
import type { DatasetItem } from './db';

// Whole chat histories, from each AI's own "export my data" file (or a Claude Code session file), turned
// into dataset items. Code the AI wrote (Claude artifacts, ChatGPT canvas, Claude Code's file edits)
// is kept as code blocks.

type Msg = DatasetItem['messages'][number];

export interface ImportResult {
  source: string;
  items: DatasetItem[];
}

const fence = (code: string, lang = '') => `\`\`\`${lang}\n${code.replace(/\n+$/, '')}\n\`\`\``;
const langOf = (path: string) => (/\.([a-z0-9]+)$/i.exec(path)?.[1] ?? '').toLowerCase();

function item(dataset: string, source: string, title: string, url: string, messages: Msg[], when?: number): DatasetItem {
  return { id: ulid(), dataset, source, title: title || 'Untitled chat', url, messages, addedAt: when && Number.isFinite(when) ? when : Date.now() };
}

/* ── ChatGPT: conversations.json (Settings → Data controls → Export data) ── */

interface GptNode {
  parent?: string | null;
  message?: {
    author?: { role?: string };
    recipient?: string;
    content?: { content_type?: string; parts?: unknown[]; text?: string; language?: string };
  } | null;
}

function chatgpt(list: Array<{ title?: string; create_time?: number; current_node?: string; mapping?: Record<string, GptNode>; conversation_id?: string; id?: string }>, dataset: string): DatasetItem[] {
  const out: DatasetItem[] = [];
  for (const conv of list) {
    const mapping = conv.mapping ?? {};
    // The thread you saw: from the last message back to the first.
    const chain: GptNode[] = [];
    let id: string | null | undefined = conv.current_node;
    while (id && mapping[id]) {
      chain.unshift(mapping[id]!);
      id = mapping[id]!.parent;
    }
    const messages: Msg[] = [];
    for (const node of chain) {
      const m = node.message;
      const role = m?.author?.role;
      const c = m?.content;
      if (!m || !c) continue;
      let text = '';
      if (c.content_type === 'text' || c.content_type === 'multimodal_text') text = (c.parts ?? []).filter((p): p is string => typeof p === 'string').join('\n');
      else if (c.content_type === 'code') text = fence(c.text ?? '', c.language && c.language !== 'unknown' ? c.language : '');
      // Canvas documents: the assistant's tool call carries the code/document.
      if (role === 'assistant' && m.recipient?.startsWith('canmore.') && typeof c.text === 'string') {
        try {
          const doc = JSON.parse(c.text) as { name?: string; content?: string; updates?: Array<{ replacement?: string }> };
          const body = doc.content ?? doc.updates?.map((u) => u.replacement ?? '').join('\n') ?? '';
          if (body) text = `${doc.name ? `**Canvas: ${doc.name}**\n\n` : ''}${fence(body)}`;
        } catch {
          /* not a canvas document */
        }
      }
      if (!text.trim() || (role !== 'user' && role !== 'assistant')) continue;
      messages.push({ role, content: text.trim() });
    }
    if (!messages.length) continue;
    const cid = conv.conversation_id ?? conv.id;
    out.push(item(dataset, 'ChatGPT', conv.title ?? '', cid ? `https://chatgpt.com/c/${cid}` : '', messages, conv.create_time ? conv.create_time * 1000 : undefined));
  }
  return out;
}

/* ── Claude: conversations.json (Settings → Privacy → Export data) ── */

interface ClaudeBlock {
  type?: string;
  text?: string;
  name?: string;
  input?: { title?: string; content?: string; language?: string; type?: string; command?: string };
}

function claude(list: Array<{ uuid?: string; name?: string; created_at?: string; chat_messages?: Array<{ sender?: string; text?: string; content?: ClaudeBlock[] }> }>, dataset: string): DatasetItem[] {
  const out: DatasetItem[] = [];
  for (const conv of list) {
    const messages: Msg[] = [];
    for (const m of conv.chat_messages ?? []) {
      const parts: string[] = [];
      for (const b of m.content ?? []) {
        if (b.type === 'text' && b.text) parts.push(b.text);
        // Artifacts (code, documents) the assistant made.
        if (b.type === 'tool_use' && b.input?.content) parts.push(`${b.input.title ? `**${b.input.title}**\n\n` : ''}${fence(b.input.content, b.input.language ?? '')}`);
      }
      const text = (parts.length ? parts.join('\n\n') : (m.text ?? '')).trim();
      if (!text) continue;
      messages.push({ role: m.sender === 'human' ? 'user' : 'assistant', content: text });
    }
    if (!messages.length) continue;
    out.push(item(dataset, 'Claude', conv.name ?? '', conv.uuid ? `https://claude.ai/chat/${conv.uuid}` : '', messages, conv.created_at ? Date.parse(conv.created_at) : undefined));
  }
  return out;
}

/* ── Gemini: Google Takeout → My Activity → Gemini Apps (MyActivity.json) ── */

function htmlText(html: string): string {
  const doc = new DOMParser().parseFromString(html, 'text/html');
  doc.querySelectorAll('pre').forEach((pre) => pre.replaceWith(doc.createTextNode(`\n${fence(pre.textContent ?? '')}\n`)));
  doc.querySelectorAll('br').forEach((br) => br.replaceWith(doc.createTextNode('\n')));
  doc.querySelectorAll('p, li, h1, h2, h3, h4, div').forEach((el) => el.append(doc.createTextNode('\n')));
  return (doc.body.textContent ?? '').replace(/\n{3,}/g, '\n\n').trim();
}

function gemini(list: Array<{ title?: string; time?: string; header?: string; products?: string[]; safeHtmlItem?: Array<{ html?: string }> }>, dataset: string): DatasetItem[] {
  const out: DatasetItem[] = [];
  for (const a of list) {
    if (!a.title?.startsWith('Prompted ')) continue;
    const prompt = a.title.slice('Prompted '.length).trim();
    const answer = (a.safeHtmlItem ?? []).map((h) => htmlText(h.html ?? '')).join('\n\n').trim();
    if (!prompt || !answer) continue;
    out.push(item(dataset, 'Gemini', prompt.slice(0, 80), '', [{ role: 'user', content: prompt }, { role: 'assistant', content: answer }], a.time ? Date.parse(a.time) : undefined));
  }
  return out;
}

/* ── Claude Code: a session file (~/.claude/projects/<project>/<session>.jsonl) ── */

function claudeCode(text: string, dataset: string, fileName: string): DatasetItem[] {
  const messages: Msg[] = [];
  let title = '';
  let first: number | undefined;
  for (const line of text.split('\n')) {
    if (!line.trim()) continue;
    let e: { type?: string; timestamp?: string; summary?: string; isSidechain?: boolean; message?: { role?: string; content?: string | Array<{ type?: string; text?: string; name?: string; input?: Record<string, unknown> }> } };
    try {
      e = JSON.parse(line);
    } catch {
      continue;
    }
    if (e.type === 'summary' && e.summary && !title) title = e.summary;
    if ((e.type !== 'user' && e.type !== 'assistant') || e.isSidechain || !e.message) continue;
    first ??= e.timestamp ? Date.parse(e.timestamp) : undefined;
    const c = e.message.content;
    const parts: string[] = [];
    if (typeof c === 'string') parts.push(c);
    else
      for (const b of c ?? []) {
        if (b.type === 'text' && b.text) parts.push(b.text);
        if (b.type === 'tool_use' && b.input) {
          const file = String(b.input['file_path'] ?? '');
          if (b.name === 'Write' && typeof b.input['content'] === 'string') parts.push(`**Wrote \`${file}\`:**\n\n${fence(b.input['content'] as string, langOf(file))}`);
          if (b.name === 'Edit' && typeof b.input['new_string'] === 'string') parts.push(`**Edited \`${file}\`:**\n\n${fence(b.input['new_string'] as string, langOf(file))}`);
        }
      }
    const content = parts.join('\n\n').trim();
    // Skip the app's own reminders and tool results; keep what you and Claude said, and the code.
    if (!content || content.startsWith('<system-reminder>') || content.startsWith('<command-')) continue;
    const role = e.type === 'user' ? 'user' : 'assistant';
    const last = messages[messages.length - 1];
    if (last && last.role === role) last.content += `\n\n${content}`;
    else messages.push({ role, content });
  }
  if (!messages.length) return [];
  return [item(dataset, 'Claude Code', title || fileName.replace(/\.jsonl$/, ''), '', messages, first)];
}

/* ── Which export is it? ── */

function fromJson(name: string, text: string, dataset: string): ImportResult | null {
  if (name.endsWith('.jsonl')) {
    const items = claudeCode(text, dataset, name);
    return items.length ? { source: 'Claude Code', items } : null;
  }
  let data: unknown;
  try {
    data = JSON.parse(text);
  } catch {
    return null;
  }
  if (!Array.isArray(data) || !data.length) return null;
  const first = data[0] as Record<string, unknown>;
  if ('mapping' in first) return { source: 'ChatGPT', items: chatgpt(data as never, dataset) };
  if ('chat_messages' in first) return { source: 'Claude', items: claude(data as never, dataset) };
  if (data.some((a) => typeof (a as { title?: unknown }).title === 'string' && ((a as { title: string }).title.startsWith('Prompted ') || (a as { header?: string }).header === 'Gemini Apps')))
    return { source: 'Gemini', items: gemini(data as never, dataset) };
  return null;
}

/** Reads an export file (.zip, conversations.json, MyActivity.json or a Claude Code .jsonl). */
export async function importHistory(file: File, dataset: string): Promise<ImportResult> {
  const name = file.name.toLowerCase();
  if (name.endsWith('.zip')) {
    const files = unzipSync(new Uint8Array(await file.arrayBuffer()), {
      filter: (f) => /(^|\/)(conversations\.json|myactivity\.json)$/i.test(f.name) || /\.jsonl$/i.test(f.name),
    });
    for (const [path, bytes] of Object.entries(files)) {
      const r = fromJson(path.toLowerCase(), strFromU8(bytes), dataset);
      if (r?.items.length) return r;
    }
    throw new Error("That zip has no chat history in it (looked for conversations.json or Gemini's MyActivity.json).");
  }
  const r = fromJson(name, await file.text(), dataset);
  if (!r?.items.length) throw new Error("That file isn't a chat history export I know (ChatGPT, Claude, Gemini Takeout or a Claude Code session).");
  return r;
}

/** Every code block in a dataset, as files for the Code Hub (one folder per chat). */
export function codeFiles(items: DatasetItem[]): Array<{ path: string; text: string }> {
  const files: Array<{ path: string; text: string }> = [];
  const used = new Set<string>();
  for (const it of items) {
    const folder = (it.title || 'chat').replace(/[<>:"/\\|?*\x00-\x1f]+/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 60) || 'chat';
    let n = 0;
    for (const m of it.messages) {
      if (m.role !== 'assistant') continue;
      for (const match of m.content.matchAll(/```([\w+#.-]*)\n([\s\S]*?)```/g)) {
        const code = match[2] ?? '';
        if (code.trim().split('\n').length < 2) continue; // one-liners aren't worth a file
        n++;
        const ext = EXT[(match[1] ?? '').toLowerCase()] ?? ((match[1] ?? '').toLowerCase() || 'txt');
        let path = `${folder}/${String(n).padStart(2, '0')}.${ext}`;
        for (let k = 2; used.has(path); k++) path = `${folder} ${k}/${String(n).padStart(2, '0')}.${ext}`;
        used.add(path);
        files.push({ path, text: code });
      }
    }
  }
  return files;
}

const EXT: Record<string, string> = {
  javascript: 'js', js: 'js', typescript: 'ts', ts: 'ts', tsx: 'tsx', jsx: 'jsx', python: 'py', py: 'py', csharp: 'cs', 'c#': 'cs', cs: 'cs',
  powershell: 'ps1', ps1: 'ps1', bash: 'sh', sh: 'sh', shell: 'sh', html: 'html', css: 'css', json: 'json', rust: 'rs', rs: 'rs', go: 'go',
  java: 'java', kotlin: 'kt', cpp: 'cpp', 'c++': 'cpp', c: 'c', sql: 'sql', yaml: 'yml', yml: 'yml', markdown: 'md', md: 'md', xml: 'xml', ruby: 'rb', php: 'php', swift: 'swift', lua: 'lua',
};
