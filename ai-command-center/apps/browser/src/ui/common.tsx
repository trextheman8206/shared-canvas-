import type { ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { SEARCH_MARK_CLOSE, SEARCH_MARK_OPEN } from '@acc/contracts';
import { initials, type Ai } from '../shared/providers';

export function AiBadge({ ai, size = 22 }: { ai: Pick<Ai, 'name' | 'color'> | null; size?: number }) {
  return (
    <span className="ai-badge" style={{ background: ai?.color ?? 'var(--panel-3)', width: size, height: size, fontSize: Math.round(size * 0.5) }} aria-hidden>
      {ai ? initials(ai.name) : '•'}
    </span>
  );
}

/** Markdown from clips and notes: links open in a new tab; raw HTML is not rendered. */
export function Md({ text }: { text: string }) {
  return (
    <div className="md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ href, children }) => (
            <a href={href} target="_blank" rel="noreferrer noopener">
              {children}
            </a>
          ),
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

export function Toast({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <div className="toast" role="status" data-testid="toast">
      {message}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}

/** Text with the search markers turned into <mark>. */
export function Marked({ text }: { text: string }) {
  const parts = text.split(new RegExp(`(${SEARCH_MARK_OPEN}[^${SEARCH_MARK_CLOSE}]*${SEARCH_MARK_CLOSE})`));
  return (
    <>
      {parts.map((p, i) =>
        p.startsWith(SEARCH_MARK_OPEN) ? <mark key={i}>{p.slice(1, -1)}</mark> : <span key={i}>{p}</span>,
      )}
    </>
  );
}

export function timeAgo(t: number): string {
  const s = Math.round((Date.now() - t) / 1000);
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return new Date(t).toLocaleDateString();
}
