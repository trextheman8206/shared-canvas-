import type { PromptVariable } from './domain';

// Prompt templates use {{name}} or {{name|default value}}.
const VAR_RE = /\{\{\s*([A-Za-z_][\w-]*)\s*(?:\|([^}]*))?\}\}/g;

/** Variables in order of first appearance. The first default given for a name wins. */
export function parseVariables(body: string): PromptVariable[] {
  const seen = new Map<string, PromptVariable>();
  for (const m of body.matchAll(VAR_RE)) {
    const name = m[1] ?? '';
    if (!name || seen.has(name)) continue;
    const def = m[2]?.trim() ?? '';
    seen.set(name, {
      name,
      label: null,
      defaultValue: def,
      multiline: /^(code|text|diff|content|input|body)$/i.test(name),
    });
  }
  return [...seen.values()];
}

export interface RenderResult {
  text: string;
  /** Variables with neither a value nor a default. */
  missing: string[];
}

export function renderTemplate(body: string, values: Record<string, string>): RenderResult {
  const missing = new Set<string>();
  const text = body.replace(VAR_RE, (_whole, name: string, def: string | undefined) => {
    const v = values[name];
    if (v !== undefined && v !== '') return v;
    const d = def?.trim() ?? '';
    if (d) return d;
    missing.add(name);
    return '';
  });
  return { text, missing: [...missing] };
}
