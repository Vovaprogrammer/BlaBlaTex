import {
  argumentAt,
  commentEnd,
  controlAt,
  environmentEnd,
  escapedControlEnd,
  literalEnd,
  plainLatexText,
  skipSpace,
  sourceText,
  type Control,
  type SourceRange,
} from './latex-syntax';
import { mathBlock, structureAt, type LatexStructure } from './latex-structures';

export type TextPart = SourceRange & {
  style: 'plain' | 'bold' | 'italic' | 'underline' | 'monospace';
  text: string;
};
type RawKind = 'latex' | 'comment' | 'document-start' | 'document-end';

export type LatexBlock = SourceRange &
  (
    | { kind: 'heading'; level: number; text: TextPart }
    | { kind: 'paragraph'; parts: TextPart[] }
    | { [Kind in RawKind]: { kind: Kind } }[RawKind]
    | LatexStructure
  );

const headings = ['chapter', 'section', 'subsection', 'subsubsection'];
const styles = new Map<string, TextPart['style']>([
  ['textbf', 'bold'],
  ['emph', 'italic'],
  ['textit', 'italic'],
  ['underline', 'underline'],
  ['texttt', 'monospace'],
]);

function trimmed(source: string, from: number, to: number) {
  const raw = source.slice(from, to);
  return { from: to - raw.trimStart().length, to: from + raw.trimEnd().length };
}

function textPart(
  source: string,
  range: SourceRange,
  style: TextPart['style'],
): TextPart | undefined {
  const text = plainLatexText(sourceText(source, range));
  if (text !== undefined) return { ...range, style, text };
}

function unknownEnd(source: string, control: Control) {
  const { name, to } = control;
  if (name === 'begin') {
    const argument = argumentAt(source, to);
    return (
      (argument && environmentEnd(source, sourceText(source, argument.value), argument.to)) ||
      source.length
    );
  }
  if (name === 'verb' || name === 'verb*') return literalEnd(source, to);
  if (name === '(' || name === '[') return source.length;
  if (/^(?:catcode|makeatletter|ExplSyntaxOn|if[a-zA-Z]*|def|gdef|edef|xdef|let)$/.test(name))
    return source.length;
  let end = to;
  while (end < source.length) {
    const next = skipSpace(source, end);
    const char = source[next];
    if (char !== '{' && char !== '[') break;
    const arg = char === '[' ? argumentAt(source, end, '[', ']') : argumentAt(source, end);
    if (!arg) return source.length;
    end = arg.to;
  }
  return end === to && /^[a-zA-Z@]/.test(name) ? commentEnd(source, to) : end;
}

export function parseLatex(source: string): LatexBlock[] {
  const blocks: LatexBlock[] = [];
  let parts: TextPart[] = [];
  function flush() {
    if (parts.length) {
      blocks.push({ kind: 'paragraph', from: parts[0]!.from, to: parts.at(-1)!.to, parts });
      parts = [];
    }
  }
  function raw(kind: 'latex' | 'comment', from: number, to: number) {
    flush();
    blocks.push({ kind, from, to });
    return to;
  }
  for (let at = 0; at < source.length;) {
    const char = source[at];
    const separator = /^\r?\n[ \t]*\r?\n/.exec(source.slice(at));
    if (separator) {
      flush();
      at += separator[0].length;
    } else if (char === '%') {
      at = raw('comment', at, commentEnd(source, at));
    } else if (char === '$') {
      const delimiter = source[at + 1] === '$' ? '$$' : '$';
      const math = mathBlock(source, at, delimiter, delimiter, delimiter === '$$');
      if (math) {
        flush();
        blocks.push(math);
        at = math.to;
      } else at = raw('latex', at, source.length);
    } else if (char === '{' || char === '}') {
      at = raw('latex', at, char === '{' ? (argumentAt(source, at)?.to ?? source.length) : at + 1);
    } else {
      const control = controlAt(source, at);
      if (control && !escapedControlEnd(source, control)) {
        if (control.name === 'begin' || control.name === 'end') {
          const arg = argumentAt(source, control.to);
          if (arg && sourceText(source, arg.value) === 'document') {
            flush();
            blocks.push({
              kind: control.name === 'begin' ? 'document-start' : 'document-end',
              from: at,
              to: arg.to,
            });
            at = arg.to;
            continue;
          }
        }
        const level = headings.indexOf(control.name.replace(/\*$/, ''));
        const style = styles.get(control.name);
        const argument = level >= 0 || style ? argumentAt(source, control.to) : undefined;
        const text = argument && textPart(source, argument.value, style ?? 'plain');
        if (argument && text && level >= 0) {
          flush();
          blocks.push({ kind: 'heading', level, text, from: at, to: argument.to });
          at = argument.to;
          continue;
        }
        if (argument && text && style) {
          parts.push(text);
          at = argument.to;
          continue;
        }
        const structure = structureAt(source, control);
        if (structure) {
          flush();
          blocks.push(structure);
          at = structure.to;
          continue;
        }
        at = raw('latex', at, unknownEnd(source, control));
        continue;
      }
      let end = at;
      for (; end < source.length;) {
        const c = source[end];
        if (c === '\\') {
          const next = escapedControlEnd(source, controlAt(source, end)!);
          if (!next) break;
          end = next;
        } else if (
          c === '%' ||
          c === '$' ||
          c === '{' ||
          c === '}' ||
          ((c === '\n' || c === '\r') && /^\r?\n[ \t]*\r?\n/.test(source.slice(end)))
        )
          break;
        else end += 1;
      }
      const range = trimmed(source, at, end);
      if (range.from < range.to) {
        const text = textPart(source, range, 'plain');
        if (text) parts.push(text);
        else raw('latex', range.from, range.to);
      }
      at = end;
    }
  }
  flush();
  return blocks;
}

export function documentBounds(source: string, blocks = parseLatex(source)): SourceRange {
  const start = blocks.find((block) => block.kind === 'document-start');
  const end = blocks.find(
    (block) => block.kind === 'document-end' && block.from >= (start?.to ?? 0),
  );
  return { from: start?.to ?? 0, to: end?.from ?? source.length };
}

export function updateLatexPart(
  blocks: LatexBlock[],
  active: TextPart,
  text: string,
  length: number,
): LatexBlock[] {
  const delta = length - (active.to - active.from);
  const resize = <T extends SourceRange>(range: T): T => {
    if (range.to <= active.from) return range;
    if (range.from >= active.to)
      return { ...range, from: range.from + delta, to: range.to + delta };
    if (range.to >= active.to) return { ...range, to: range.to + delta };
    return range;
  };
  const update = (part: TextPart) =>
    part === active ? { ...part, to: active.from + length, text } : resize(part);
  return blocks.map((block) => {
    if (block.kind === 'heading') return { ...resize(block), text: update(block.text) };
    if (block.kind === 'paragraph') {
      // Пустой активный абзац сохраняет поле ввода до следующего структурного изменения.
      if (block.parts.includes(active))
        return { ...block, to: block.to + delta, parts: block.parts.map(update) };
      return { ...resize(block), parts: block.parts.map(update) };
    }
    return resize(block);
  });
}
