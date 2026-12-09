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

export interface Conversation {
  title: string;
  url: string;
  html: string;
  text: string;
}

/** The whole chat on the page (its main area), for saving or carrying over to another AI. */
export function readConversation(): Conversation {
  const root = (document.querySelector('main') as HTMLElement | null) ?? document.body;
  const clone = root.cloneNode(true) as HTMLElement;
  clone.querySelectorAll('script, style, noscript, svg, button, textarea, input, select, nav, footer, [contenteditable="true"], [role="textbox"]').forEach((n) => n.remove());
  return { title: document.title, url: location.href, html: clone.innerHTML, text: (root.innerText || clone.textContent || '').trim() };
}

export interface FillResult {
  ok: boolean;
  how: 'email' | 'code' | 'code-boxes' | 'no-field';
}

/** Types your address into the site's email box (you press Continue yourself). */
export function fillEmail(email: string): FillResult {
  const visible = (el: HTMLElement) => {
    const r = el.getBoundingClientRect();
    return r.width > 20 && r.height > 8 && getComputedStyle(el).visibility !== 'hidden';
  };
  const field = [
    ...document.querySelectorAll<HTMLInputElement>(
      'input[type="email"], input[autocomplete~="email"], input[autocomplete="username"], input[name*="email" i], input[id*="email" i], input[placeholder*="email" i]',
    ),
  ].find((el) => visible(el) && !el.disabled && !el.readOnly);
  if (!field) return { ok: false, how: 'no-field' };
  field.focus();
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
  setter?.call(field, email);
  field.dispatchEvent(new Event('input', { bubbles: true }));
  field.dispatchEvent(new Event('change', { bubbles: true }));
  return { ok: true, how: 'email' };
}

/** Types a sign-in code into the site's code box (or row of one-digit boxes). Never submits. */
export function fillCode(code: string): FillResult {
  const visible = (el: HTMLElement) => {
    const r = el.getBoundingClientRect();
    return r.width > 8 && r.height > 8 && getComputedStyle(el).visibility !== 'hidden';
  };
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
  const put = (el: HTMLInputElement, value: string) => {
    el.focus();
    setter?.call(el, value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
  };
  const inputs = [...document.querySelectorAll<HTMLInputElement>('input:not([type="hidden"]):not([type="email"]):not([type="password"])')].filter(
    (el) => visible(el) && !el.disabled && !el.readOnly,
  );
  // A row of one-character boxes: one character each.
  const boxes = inputs.filter((el) => el.maxLength === 1);
  if (boxes.length >= code.length && code.length >= 4) {
    code.split('').forEach((ch, i) => put(boxes[i]!, ch));
    return { ok: true, how: 'code-boxes' };
  }
  const field =
    inputs.find((el) => el.autocomplete === 'one-time-code') ??
    inputs.find((el) => /code|otp|token|verif/i.test(`${el.name} ${el.id} ${el.placeholder} ${el.getAttribute('aria-label') ?? ''}`)) ??
    inputs.find((el) => el === document.activeElement) ??
    inputs.find((el) => el.inputMode === 'numeric');
  if (!field) return { ok: false, how: 'no-field' };
  put(field, code);
  return { ok: true, how: 'code' };
}

/** Whether the page shows an email box or a code box right now. */
export function signinFields(): { email: boolean; code: boolean } {
  const vis = (el: Element) => (el as HTMLElement).getBoundingClientRect().width > 8;
  const email = [...document.querySelectorAll('input[type="email"], input[autocomplete~="email"], input[name*="email" i], input[placeholder*="email" i]')].some(vis);
  const code = [...document.querySelectorAll('input[autocomplete="one-time-code"], input[name*="code" i], input[id*="code" i], input[placeholder*="code" i], input[maxlength="1"]')].some(vis);
  return { email, code };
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
