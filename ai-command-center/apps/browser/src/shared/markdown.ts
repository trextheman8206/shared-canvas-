import TurndownService from 'turndown';
import { gfm } from 'turndown-plugin-gfm';

let turndown: TurndownService | null = null;

/** A page's selected HTML → Markdown (keeps code blocks, lists, tables). Parsed inertly: nothing runs or loads. */
export function htmlToMarkdown(html: string): string {
  if (!turndown) {
    turndown = new TurndownService({ headingStyle: 'atx', codeBlockStyle: 'fenced', bulletListMarker: '-', emDelimiter: '*' });
    turndown.use(gfm);
    turndown.remove(['script', 'style', 'meta', 'link', 'noscript', 'iframe', 'object', 'button']);
    turndown.remove((node) => node.nodeName.toLowerCase() === 'svg');
  }
  const doc = new DOMParser().parseFromString(html, 'text/html');
  return turndown.turndown(doc.body).trim();
}
