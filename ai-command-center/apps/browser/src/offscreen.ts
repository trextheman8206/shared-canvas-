import { htmlToMarkdown } from './shared/markdown';

// A hidden extension page with a DOM, used only to turn selected HTML into Markdown for Clips.
chrome.runtime.onMessage.addListener((msg: { type?: string; html?: string }, _sender, reply) => {
  if (msg.type !== 'html-to-md' || typeof msg.html !== 'string') return false;
  try {
    reply({ md: htmlToMarkdown(msg.html) });
  } catch {
    reply({ md: null });
  }
  return false;
});
