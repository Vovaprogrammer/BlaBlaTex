import { expect, test } from 'vitest';
import { parseLatex, updateLatexPart } from './latex-blocks';
import { escapeLatexText, plainLatexText, replaceLatexRange, sourceText } from './latex-syntax';

test('сохраняет границы команд, комментариев и вложенных окружений', () => {
  const raw = String.raw`\begin{custom}
% \end{custom}
\begin{verbatim}
\section{Ложный раздел}
\end{verbatim}
\command[опция {]}]{сложный {аргумент}}
\end{custom}`;
  const source = '\\section{Глава}\r\n\r\n' + raw + '\r\n\r\nСледующий абзац.';
  const blocks = parseLatex(source);
  expect(blocks.map((block) => block.kind)).toEqual(['heading', 'latex', 'paragraph']);
  expect(sourceText(source, blocks[1]!)).toBe(raw);
  const heading = blocks[0];
  if (heading?.kind !== 'heading') throw new Error('В примере ожидается заголовок');
  const updated = replaceLatexRange(source, heading.text, 'Новый раздел');
  expect(updated).toBe(source.replace('Глава', 'Новый раздел'));
});

test('незакрытые окружения и группы сохраняются целиком', () => {
  for (const raw of ['\\begin{custom}\n\\section{Вложенный}', '\\custom{пример {без конца']) {
    expect(parseLatex(raw)).toEqual([{ from: 0, to: raw.length, kind: 'latex' }]);
  }
});

test('при очистке поля и наборе пробела диапазоны следующих блоков сдвигаются', () => {
  const source = 'Первый\n\nВторой';
  const original = parseLatex(source);
  const paragraph = original[0];
  if (paragraph?.kind !== 'paragraph') throw new Error('В примере ожидается абзац');
  const first = paragraph.parts[0]!;
  const cleared = updateLatexPart(original, first, '', 0);
  const empty = cleared[0];
  if (empty?.kind !== 'paragraph') throw new Error('Пустой абзац должен оставаться доступным');
  const typed = updateLatexPart(cleared, empty.parts[0]!, 'Новый ', 6);
  expect(typed[0]).toMatchObject({ to: 6, parts: [{ from: 0, to: 6, text: 'Новый ' }] });
  expect(sourceText('Новый \n\nВторой', typed[1]!)).toBe('Второй');
});

test('экранирование буквального текста обратимо, включая управляющие символы', () => {
  const literal = 'А & Б: 20% $5 {x_y} #1 ~ ^ \\ ‰\u00a0В';
  expect(escapeLatexText(literal)).toBe(
    'А \\& Б: 20\\% \\$5 \\{x\\_y\\} \\#1 \\textasciitilde{} \\textasciicircum{} \\textbackslash{} ‰~В',
  );
  expect(plainLatexText(escapeLatexText(literal))).toBe(literal);
});
