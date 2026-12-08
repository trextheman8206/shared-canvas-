// Functions that run INSIDE a web page, only when you ask (composer "Paste into page", or saving a
// selection to Clips). chrome.scripting serializes each function on its own, so they must not
// use anything from outside their own body.

export interface InsertResult {
  ok: boolean;
  how: 'insertText' | 'value' | 'no-field' | 'blocked';
}

/** Puts your prompt into the page's message box. Never presses Enter: you review and send. */
export function insertPrompt(text: string): InsertResult {
  const isEditable = (el: Element | null): el is HTMLElement =>
    !!el &&
    (el instanceof HTMLTextAreaElement ||
      (el instanceof HTMLInputElement && ['text', 'search', ''].includes(el.type)) ||
      (el as HTMLElement).isContentEditable);
  const isVisible = (el: HTMLElement) => {
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    return r.width > 40 && r.height > 12 && style.visibility !== 'hidden' && style.display !== 'none';
  };
  let target: HTMLElement | null = isEditable(document.activeElement) ? (document.activeElement as HTMLElement) : null;
  if (!target) {
    const candidates = [
      ...document.querySelectorAll<HTMLElement>('textarea, [contenteditable="true"], [contenteditable=""], [role="textbox"], input[type="text"]'),
    ].filter((el) => isEditable(el) && isVisible(el));
    // Chat boxes sit low on the page: prefer the lowest one.
    candidates.sort((a, b) => b.getBoundingClientRect().bottom - a.getBoundingClientRect().bottom);
    target = candidates[0] ?? null;
  }
  if (!target) return { ok: false, how: 'no-field' };
  target.focus();
  if (document.execCommand('insertText', false, text)) return { ok: true, how: 'insertText' };
  if (target instanceof HTMLTextAreaElement || target instanceof HTMLInputElement) {
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(target), 'value')?.set;
    setter?.call(target, target.value + text);
    target.dispatchEvent(new Event('input', { bubbles: true }));
    return { ok: true, how: 'value' };
  }
  return { ok: false, how: 'blocked' };
}

export interface PageSelection {
  text: string;
  html: string;
  url: string;
  title: string;
}

/** What you selected on the page, as text and as HTML (for keeping bold, lists and code). */
export function readSelection(): PageSelection | null {
  const sel = window.getSelection();
  const text = sel?.toString() ?? '';
  if (!sel || !text.trim()) return null;
  const box = document.createElement('div');
  for (let i = 0; i < sel.rangeCount; i++) box.appendChild(sel.getRangeAt(i).cloneContents());
  return { text, html: box.innerHTML, url: location.href, title: document.title };
}
