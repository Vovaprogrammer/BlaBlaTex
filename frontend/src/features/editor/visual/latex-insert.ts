import { escapeLatexText, replaceLatexRange, type SourceRange } from './latex-syntax';

export type LatexInsert =
  | { kind: 'heading'; level: 'section' | 'subsection' | 'subsubsection'; text: string }
  | { kind: 'bold' | 'italic' | 'quote'; text: string }
  | { kind: 'list'; numbered: boolean; items: string[] }
  | { kind: 'table'; caption: string; label: string; rows: string[][] }
  | { kind: 'figure'; caption: string; label: string; path: string }
  | { kind: 'math'; expression: string; label: string }
  | { kind: 'reference'; label: string; command: 'ref' | 'eqref' | 'cite'; pages?: string };

export type InsertionAnchor = {
  blockAfter?: number;
  inline?: SourceRange;
  sample?: string;
};

const command = (name: string, ...args: string[]) =>
  '\\' + name + args.map((arg) => '{' + arg + '}').join('');

const environment = (name: string, content: string, ...args: string[]) =>
  command('begin', name, ...args) + '\n' + content + '\n' + command('end', name);

function oneLine(text: string) {
  return escapeLatexText(text.trim().replace(/\s*[\r\n]+\s*/g, ' '));
}

export function validLatexLabel(label: string) {
  return /^[\p{L}\d][\p{L}\d:._-]*$/u.test(label);
}

export function serializeInsertion(element: LatexInsert): string {
  switch (element.kind) {
    case 'heading':
      return command(element.level, oneLine(element.text));
    case 'bold':
    case 'italic':
      return command(element.kind === 'bold' ? 'textbf' : 'emph', oneLine(element.text));
    case 'quote':
      return environment('quote', escapeLatexText(element.text.trim()));
    case 'list':
      return environment(
        element.numbered ? 'enumerate' : 'itemize',
        element.items.map((item) => '\\item ' + oneLine(item)).join('\n'),
      );
    case 'figure':
      return command('bbtScreenshot', element.path, oneLine(element.caption), element.label);
    case 'table': {
      const columns =
        '|' + Array.from({ length: element.rows[0]?.length ?? 0 }, () => 'l|').join('');
      const rows = element.rows.map((row) => row.map(oneLine).join(' & ') + ' \\\\ \\hline');
      return environment(
        'bbttable',
        environment('tabular', '\\hline\n' + rows.join('\n'), columns),
        oneLine(element.caption),
        element.label,
      );
    }
    case 'math':
      return environment(
        element.label ? 'equation' : 'equation*',
        (element.label ? command('label', element.label) + '\n' : '') + element.expression.trim(),
      );
    case 'reference':
      if (element.command === 'cite' && element.pages)
        return '\\cite[' + oneLine(element.pages) + ']{' + element.label + '}';
      return command(element.command, element.label);
  }
}

export function placeInsertion(
  source: string,
  element: LatexInsert,
  anchor: InsertionAnchor,
  bounds: SourceRange,
): { source: string; offset: number } {
  const eol = source.includes('\r\n') ? '\r\n' : '\n';
  const serialized = serializeInsertion(element).replace(/\r?\n/g, eol);
  const inline =
    element.kind === 'bold' || element.kind === 'italic' || element.kind === 'reference';
  if (
    inline &&
    anchor.inline &&
    anchor.inline.from >= bounds.from &&
    anchor.inline.to <= bounds.to
  ) {
    if (element.kind === 'reference' && element.command === 'cite') {
      const { to } = anchor.inline;
      const space = /[\p{L}\d)\]]/u.test(source[to - 1] ?? '') ? '~' : '';
      return {
        source: replaceLatexRange(source, { from: to, to }, space + serialized),
        offset: to,
      };
    }
    return {
      source: replaceLatexRange(source, anchor.inline, serialized),
      offset: anchor.inline.from,
    };
  }

  const offset = Math.max(bounds.from, Math.min(anchor.blockAfter ?? bounds.to, bounds.to));
  const before = source.slice(0, offset);
  const after = source.slice(offset);
  const prefix =
    !before || /\r?\n[ \t]*\r?\n$/.test(before) ? '' : before.endsWith('\n') ? eol : eol + eol;
  const suffix = !after
    ? eol
    : /^\r?\n[ \t]*\r?\n/.test(after)
      ? ''
      : after.startsWith('\n') || after.startsWith('\r\n')
        ? eol
        : eol + eol;
  return { source: before + prefix + serialized + suffix + after, offset: offset + prefix.length };
}
