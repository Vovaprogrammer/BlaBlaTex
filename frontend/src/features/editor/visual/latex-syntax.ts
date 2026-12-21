export type SourceRange = { from: number; to: number };

export type Control = SourceRange & { name: string };
export type Argument = SourceRange & { value: SourceRange };

export function controlAt(source: string, from: number): Control | undefined {
  if (source[from] !== '\\') return;
  const name = /^[a-zA-Z@]+\*?|^[\s\S]/.exec(source.slice(from + 1))?.[0] ?? '';
  return { name, from, to: from + 1 + name.length };
}

export function commentEnd(source: string, from: number) {
  const end = source.indexOf('\n', from);
  return end < 0 ? source.length : end;
}

export function skipSpace(source: string, from: number) {
  const whitespace = /^[ \t]*(?:\r?\n[ \t]*)?/.exec(source.slice(from));
  return from + (whitespace?.[0].length ?? 0);
}

export function argumentAt(
  source: string,
  position: number,
  open = '{',
  close = '}',
): Argument | undefined {
  const from = skipSpace(source, position);
  if (source[from] !== open) return;
  let depth = 1;
  let braces = 0;
  for (let at = from + 1; at < source.length; at += 1) {
    const char = source[at];
    if (char === '\\') {
      at = (controlAt(source, at)?.to ?? at + 1) - 1;
    } else if (char === '%') {
      at = commentEnd(source, at);
    } else if (open === '[' && char === '{') {
      braces += 1;
    } else if (open === '[' && char === '}') {
      braces = Math.max(0, braces - 1);
    } else if (!braces && char === open) {
      depth += 1;
    } else if (!braces && char === close && --depth === 0) {
      return { from, to: at + 1, value: { from: from + 1, to: at } };
    }
  }
}

export const sourceText = (source: string, range: SourceRange) =>
  source.slice(range.from, range.to);

const escapes: Record<string, string> = {
  '\\': '\\textbackslash{}',
  '{': '\\{',
  '}': '\\}',
  '#': '\\#',
  $: '\\$',
  '%': '\\%',
  '&': '\\&',
  _: '\\_',
  '^': '\\textasciicircum{}',
  '~': '\\textasciitilde{}',
  '\u00a0': '~',
};
const literalByEscape = new Map(
  Object.entries(escapes).map(([literal, escape]) => [escape, literal]),
);
const escapePattern = /\\(?:textbackslash\{\}|textasciicircum\{\}|textasciitilde\{\}|[{}#$%&_])|~/g;

export function escapeLatexText(text: string) {
  return Array.from(text, (char) => escapes[char] ?? char).join('');
}

export function plainLatexText(source: string) {
  const remainder = source.replace(escapePattern, '');
  if (/\r(?!\n)|[\\{}#$%&_^]/.test(remainder)) return;
  return source.replace(escapePattern, (escape) => literalByEscape.get(escape) ?? escape);
}

export function replaceLatexRange(source: string, range: SourceRange, replacement: string) {
  return source.slice(0, range.from) + replacement + source.slice(range.to);
}

export function lineAt(source: string, offset: number) {
  return source.slice(0, offset).split('\n').length;
}

export function textOffsetInSource(source: string, offset: number) {
  let visible = 0;
  let raw = 0;
  const token =
    /\\(?:textbackslash\{\}|textasciicircum\{\}|textasciitilde\{\}|[{}#$%&_])|\r\n|[\s\S]/gy;
  while (visible < offset) {
    const match = token.exec(source);
    if (!match) break;
    raw = token.lastIndex;
    visible += 1;
  }
  return raw;
}

export function escapedControlEnd(source: string, control: Control) {
  const bare = sourceText(source, control);
  if (literalByEscape.has(bare)) return control.to;
  if (literalByEscape.has(bare + '{}') && source.startsWith('{}', control.to))
    return control.to + 2;
}

export function delimitedEnd(source: string, from: number, delimiter: string) {
  for (let at = from; at < source.length; at += 1) {
    if (source.startsWith(delimiter, at) && (delimiter !== '$' || source[at + 1] !== '$'))
      return at;
    if (source[at] === '\\') at = (controlAt(source, at)?.to ?? at + 1) - 1;
    else if (source[at] === '%') at = commentEnd(source, at);
    else if (source.startsWith('$$', at)) at += 1;
  }
}

const verbatim = new Set(['verbatim', 'verbatim*', 'lstlisting', 'minted', 'Verbatim']);

export function environmentEnd(source: string, name: string, body: number): number | undefined {
  const stack = [name];
  for (let at = body; at < source.length;) {
    const current = stack.at(-1)!;
    if (verbatim.has(current)) {
      const end = '\\end{' + current + '}';
      const found = source.indexOf(end, at);
      if (found < 0) return;
      at = found + end.length;
      stack.pop();
      if (!stack.length) return at;
      continue;
    }
    if (source[at] === '%') {
      at = commentEnd(source, at) + 1;
      continue;
    }
    const control = controlAt(source, at);
    if (!control) {
      at += 1;
      continue;
    }
    at = control.to;
    if (control.name === 'verb' || control.name === 'verb*') {
      at = literalEnd(source, at);
    } else if (control.name === 'begin' || control.name === 'end') {
      const argument = argumentAt(source, at);
      if (!argument) return;
      const environment = sourceText(source, argument.value);
      at = argument.to;
      if (control.name === 'begin') stack.push(environment);
      else if (current === environment) {
        stack.pop();
        if (!stack.length) return at;
      } else return;
    }
  }
}

export function literalEnd(source: string, position: number) {
  const delimiter = source[position];
  const lineEnd = commentEnd(source, position);
  if (!delimiter || /\s/.test(delimiter)) return lineEnd;
  const end = source.indexOf(delimiter, position + 1);
  return end < 0 || end >= lineEnd ? lineEnd : end + 1;
}
