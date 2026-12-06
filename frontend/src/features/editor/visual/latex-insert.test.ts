import { expect, test } from 'vitest';
import { documentBounds, parseLatex } from './latex-blocks';
import { placeInsertion, serializeInsertion, type LatexInsert } from './latex-insert';
import { sourceText } from './latex-syntax';

test('блоки вставляются в тело документа, а преамбула и конец файла сохраняются', () => {
  const source =
    '\\documentclass{article}\r\n\\begin{document}\r\nВведение.\r\n\\end{document}\r\n';
  const result = placeInsertion(
    source,
    { kind: 'quote', text: 'Текст & цитата.' },
    {},
    documentBounds(source),
  );
  expect(result.source).toBe(
    source.replace(
      '\\end{document}',
      '\r\n\\begin{quote}\r\nТекст \\& цитата.\r\n\\end{quote}\r\n\r\n\\end{document}',
    ),
  );
  expect(result.source.slice(result.offset)).toMatch(/^\\begin\{quote\}/);
});

test('форматирование заменяет только выделенный диапазон', () => {
  const source = 'Тест \\% сохранён.';
  const from = source.indexOf('\\');
  const result = placeInsertion(
    source,
    { kind: 'bold', text: '%' },
    { inline: { from, to: from + 2 } },
    documentBounds(source),
  );
  expect(result.source).toBe('Тест \\textbf{\\%} сохранён.');
});

test.each([
  [
    { kind: 'list', numbered: false, items: ['A & B', '100%'] },
    { kind: 'list', items: ['A & B', '100%'] },
  ],
  [
    {
      kind: 'table',
      caption: 'Доля, %',
      rows: [
        ['Группа', 'A & B'],
        ['', '50%'],
      ],
      label: 'tab:data',
    },
    {
      kind: 'table',
      caption: 'Доля, %',
      rows: [
        ['Группа', 'A & B'],
        ['', '50%'],
      ],
      label: 'tab:data',
    },
  ],
  [
    { kind: 'figure', path: 'materials/рисунок 1.png', caption: 'A_B', label: 'fig:one' },
    { kind: 'figure', path: 'materials/рисунок 1.png', caption: 'A_B', label: 'fig:one' },
  ],
  [
    { kind: 'math', expression: '\\frac{x}{y}', label: 'eq:one' },
    { kind: 'math', expression: '\\frac{x}{y}', label: 'eq:one' },
  ],
  [
    { kind: 'reference', label: 'book', command: 'cite' },
    { kind: 'reference', text: 'book', command: 'cite' },
  ],
] satisfies [LatexInsert, Record<string, unknown>][])(
  'вставленный $kind открывается визуально и сохраняет исходные границы',
  (item, expected) => {
    const source = serializeInsertion(item);
    const blocks = parseLatex(source);
    expect(blocks).toHaveLength(1);
    expect(blocks[0]).toMatchObject(expected);
    expect(sourceText(source, blocks[0]!)).toBe(source);
  },
);
