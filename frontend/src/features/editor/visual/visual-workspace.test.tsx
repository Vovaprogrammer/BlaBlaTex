import { EditorView } from '@codemirror/view';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { expect, test } from 'vitest';
import { demoId, mockState, newFile, type Schemas } from '@/mocks/data';
import { renderApp } from '@/test/render-app';
import { server } from '@/test/server';

const filename = 'sections/analysis.tex';
const original = '\\section{Раздел}\n\nТекст.\n\n% Комментарий\n\\custom[опция]{Данные}\n';

test('режимы ВКР используют один исходник и черновик, а лабораторная сохраняет исходный редактор', async () => {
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

test('для лабораторной сохраняется исходный редактор', async () => {
  renderApp('/projects/' + demoId + '?file=main.tex');
  expect(await screen.findByRole('textbox', { name: 'Редактор main.tex' })).toBeVisible();
  expect(screen.queryByRole('group', { name: 'Режим редактора' })).not.toBeInTheDocument();
});
