import {
  argumentAt,
  delimitedEnd,
  environmentEnd,
  plainLatexText,
  sourceText,
  type Control,
  type SourceRange,
} from './latex-syntax';

export type LatexStructure = SourceRange &
  (
    | { kind: 'figure'; path: string; caption: string; label: string }
    | { kind: 'table'; caption: string; label: string; rows: string[][] }
    | { kind: 'list'; numbered: boolean; items: string[] }
    | { kind: 'quote'; text: string }
    | { kind: 'reference'; command: string; text: string; pages?: string }
    | { kind: 'math'; expression: string; display: boolean; label?: string }
  );

function argumentsFrom(source: string, from: number, count: number) {
  const values: string[] = [];
  let to = from;
  for (let index = 0; index < count; index += 1) {
    const arg = argumentAt(source, to);
    if (!arg) return;
    values.push(sourceText(source, arg.value));
    to = arg.to;
  }
  return { values, to };
}

export function mathBlock(
  source: string,
  from: number,
  opening: string,
  closing: string,
  display: boolean,
): LatexStructure | undefined {
  const body = from + opening.length;
  const end = delimitedEnd(source, body, closing);
  if (end === undefined) return;
  return {
    kind: 'math',
    from,
    to: end + closing.length,
    expression: source.slice(body, end),
    display,
  };
}

function readTable(body: string) {
  const tabular = /^\s*\\begin\{tabular\}/.exec(body);
  if (!tabular || !/\\end\{tabular\}\s*$/.test(body)) return;
  const columns = argumentAt(body, tabular[0].length);
  if (!columns || !/^[ |lcr]+$/.test(sourceText(body, columns.value))) return;
  const count = sourceText(body, columns.value).replace(/[ |]/g, '').length;
  const rows = body.slice(columns.to, body.lastIndexOf('\\end{tabular}')).split(/\\\\/);
  const decoded = rows
    .map((row) => row.replace(/^\s*(?:\\hline\s*)+/, '').trim())
    .filter(Boolean)
    .map((row) => row.split(/(?<!\\)&/).map((cell) => plainLatexText(cell.trim())));
  if (!decoded.length || decoded.some((row) => row.length !== count || row.includes(undefined)))
    return;
  return decoded.map((row) => row.map((cell) => cell ?? ''));
}

export function structureAt(source: string, control: Control): LatexStructure | undefined {
  const { name, from, to } = control;
  if (name === '(' || name === '[')
    return mathBlock(source, from, '\\' + name, name === '(' ? '\\)' : '\\]', name === '[');
  if (name === 'bbtScreenshot') {
    const width = argumentAt(source, to, '[', ']');
    const data = argumentsFrom(source, width?.to ?? to, 3);
    if (!data) return;
    const [path = '', raw = '', label = ''] = data.values;
    const caption = plainLatexText(raw);
    if (path && caption !== undefined)
      return { kind: 'figure', from, to: data.to, path, caption, label };
  }
  if (/^(?:ref|eqref|cite|parencite|textcite)$/.test(name)) {
    const first = argumentAt(source, to, '[', ']');
    const second = first && argumentAt(source, first.to, '[', ']');
    const data = argumentsFrom(source, second?.to ?? first?.to ?? to, 1);
    if (data?.values[0]) {
      const postnote = second ?? first;
      const pages = postnote && plainLatexText(sourceText(source, postnote.value));
      return {
        kind: 'reference',
        from,
        to: data.to,
        command: name,
        text: data.values[0],
        pages: pages?.replace(/--/g, '–'),
      };
    }
  }
  if (name !== 'begin') return;
  const environment = argumentAt(source, to);
  if (!environment) return;
  const type = sourceText(source, environment.value);
  if (
    !/^(?:itemize|enumerate|quote|quotation|equation\*?|align\*?|displaymath|bbttable)$/.test(type)
  )
    return;
  const end = environmentEnd(source, type, environment.to);
  if (end === undefined) return;
  const close = source.lastIndexOf('\\end', end - 1);
  const body = source.slice(environment.to, close);
  const range = { from, to: end };
  if (type === 'itemize' || type === 'enumerate') {
    const [preamble, ...raw] = body.split(/(?<!\\)\\item(?![a-zA-Z@])/);
    if (preamble?.trim() || !raw.length) return;
    const items = raw.map((item) => plainLatexText(item.trim()));
    if (items.every((item): item is string => item !== undefined && !item.startsWith('[')))
      return { ...range, kind: 'list', numbered: type === 'enumerate', items };
    return;
  }
  if (type === 'quote' || type === 'quotation') {
    const text = plainLatexText(body.trim());
    if (text !== undefined) return { ...range, kind: 'quote', text };
    return;
  }
  if (type === 'bbttable') {
    const data = argumentsFrom(source, environment.to, 2);
    if (!data || data.to > close) return;
    const caption = plainLatexText(data.values[0] ?? '');
    const rows = readTable(source.slice(data.to, close));
    if (caption !== undefined && rows)
      return { ...range, kind: 'table', caption, label: data.values[1] ?? '', rows };
    return;
  }
  const label = /\\label\{([^{}\\%]*)\}/.exec(body);
  const expression = body.replace(/\\label\{[^{}\\%]*\}/g, '').trim();
  return {
    ...range,
    kind: 'math',
    expression: type.startsWith('align')
      ? '\\begin{aligned}' + expression + '\\end{aligned}'
      : expression,
    display: true,
    label: label?.[1],
  };
}
