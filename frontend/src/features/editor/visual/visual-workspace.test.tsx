import { EditorView } from '@codemirror/view';
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { expect, test } from 'vitest';
import { demoId, mockState, newFile, type Schemas } from '@/mocks/data';
import { renderApp } from '@/test/render-app';
import { server } from '@/test/server';

const filename = 'sections/analysis.tex';
const original = '\\section{Раздел}\n\nТекст.\n\n% Комментарий\n\\custom[опция]{Данные}\n';

function openVkr() {
  const project = mockState.current.projects.get(demoId)!;
  project.project.kind = 'vkr';
  project.project.template_slug = 'mtuci-vkr';
  project.files.set(filename, newFile(filename, original));
  server.use(
    http.get('/api/v1/projects/:pid/vkr/outline', () =>
      HttpResponse.json<Schemas['VkrOutline']>({
        source_revision: 'revision',
        sections: [
          {
            section_id: 'analysis',
            kind: 'section',
            title: 'Раздел',
            heading: { path: filename, start_line: 1, end_line: 1, version: 1 },
            ranges: [],
          },
        ],
        introduction: { goal: null, tasks: [] },
        incomplete: false,
      }),
    ),
  );
  renderApp('/projects/' + demoId);
  return project;
}

test('режимы ВКР используют один исходник и черновик', async () => {
  const project = openVkr();
  const user = userEvent.setup();
  await user.click(await screen.findByRole('button', { name: /^Раздел$/ }));
  const source = () => screen.findByRole('textbox', { name: 'Редактор ' + filename });
  const readSource = async () => EditorView.findFromDOM(await source())!.state.doc.toString();
  expect(await readSource()).toBe(original);
  await user.click(screen.getByRole('button', { name: 'Визуальный' }));
  expect(await screen.findByText('Фрагмент LaTeX')).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'LaTeX' }));
  expect(await readSource()).toBe(original);
  expect(project.files.get(filename)?.info.version).toBe(1);

  await user.click(screen.getByRole('button', { name: 'Визуальный' }));
  const paragraph = await screen.findByRole('textbox', { name: 'Текст абзаца' });
  await user.clear(paragraph);
  expect(paragraph).toBeInTheDocument();
  expect(paragraph).toHaveValue('');
  expect(paragraph).not.toHaveAttribute('readonly');
  act(() => paragraph.focus());
  expect(paragraph).toHaveFocus();
  await user.keyboard('Доля 25% и A_B.');
  expect(paragraph).toBeInTheDocument();
  expect(paragraph).toHaveValue('Доля 25% и A_B.');
  await user.click(screen.getByRole('button', { name: 'LaTeX' }));
  const updated = original.replace('Текст.', 'Доля 25\\% и A\\_B.');
  expect(await readSource()).toBe(updated);
  await waitFor(() => expect(project.files.get(filename)?.text).toBe(updated));
});

test('таблица вставляется из панели в LaTeX и отображается при переключении режима', async () => {
  const project = openVkr();
  const user = userEvent.setup();
  await user.click(await screen.findByRole('button', { name: /^Раздел$/ }));
  await screen.findByRole('textbox', { name: 'Редактор ' + filename });
  await user.click(screen.getByRole('button', { name: /^Вставить$/ }));
  const dialog = within(screen.getByRole('dialog', { name: 'Вставить элемент' }));
  await user.selectOptions(dialog.getByRole('combobox', { name: 'Тип элемента' }), 'table');
  await user.type(dialog.getByRole('textbox', { name: 'Подпись' }), 'Отношение, %');
  await user.type(dialog.getByRole('textbox', { name: 'Строка 1, столбец 2' }), 'A&B');
  await user.click(dialog.getByRole('button', { name: 'Вставить элемент' }));
  await user.click(screen.getByRole('button', { name: 'Визуальный' }));
  const table = await screen.findByRole('table', { name: 'Отношение, %' });
  expect(within(table).getByRole('cell', { name: 'A&B' })).toBeVisible();
  await waitFor(() => {
    const saved = project.files.get(filename)?.text;
    expect(saved).toContain('\\begin{bbttable}{Отношение, \\%}{}');
    expect(saved).toContain(' & A\\&B');
    expect(saved?.replace(/\n\n\\begin\{bbttable\}[\s\S]+?\\end\{bbttable\}/, '')).toContain(
      '% Комментарий\n\\custom[опция]{Данные}',
    );
  });
});

test('для лабораторной сохраняется исходный редактор', async () => {
  renderApp('/projects/' + demoId + '?file=main.tex');
  expect(await screen.findByRole('textbox', { name: 'Редактор main.tex' })).toBeVisible();
  expect(screen.queryByRole('group', { name: 'Режим редактора' })).not.toBeInTheDocument();
});
