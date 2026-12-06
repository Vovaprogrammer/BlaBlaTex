import { EditorView } from '@codemirror/view';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { expect, test, vi } from 'vitest';
import { demoId, mockState, newFile, timestamp, type Schemas } from '@/mocks/data';
import { renderApp } from '@/test/render-app';
import { server } from '@/test/server';

const chapter = {
  section_id: 'chapter',
  title: 'Постановка задачи',
  kind: 'chapter',
  heading: { path: 'chapter.tex', start_line: 2, end_line: 2, version: 1 },
  ranges: [],
} satisfies Schemas['OutlineSection'];

function openVkr() {
  const project = mockState.current.projects.get(demoId)!;
  project.project.kind = 'vkr';
  project.project.template_slug = 'mtuci-vkr';
  project.files.set(
    'chapter.tex',
    newFile('chapter.tex', 'Первая строка\n\\chapter{Постановка задачи}'),
  );
  server.use(
    http.get('/api/v1/projects/:pid/vkr/outline', () =>
      HttpResponse.json<Schemas['VkrOutline']>({
        source_revision: 'revision',
        sections: [chapter],
        introduction: { goal: null, tasks: [] },
        incomplete: false,
      }),
    ),
  );
  return renderApp(`/projects/${demoId}`);
}

function addPdf(document: Schemas['BuildOut']['document']) {
  const build: Schemas['BuildOut'] = {
    id: `build-${document}`,
    document,
    project_id: demoId,
    status: 'ok',
    has_pdf: true,
    engine: 'xelatex',
    pages: 3,
    errors: [],
    warnings_count: 0,
    duration_ms: 100,
    created_at: timestamp,
  };
  mockState.current.builds.set(build.id, build);
  return build.id;
}

test('оглавление открывает строку главы рядом с её страницей в выбранной электронной копии', async () => {
  addPdf('main');
  const buildId = addPdf('electronic');
  const map = vi.fn(({ request, params }) => {
    expect(params.section).toBe('chapter');
    expect(Object.fromEntries(new URL(request.url).searchParams)).toEqual({
      build_id: buildId,
      source_revision: 'revision',
    });
    return HttpResponse.json<Schemas['VkrPage']>({
      build_id: buildId,
      document: 'electronic',
      status: 'mapped',
      first_page: 3,
    });
  });
  server.use(http.get('/api/v1/projects/:pid/vkr/outline/:section/page', map));
  openVkr();
  const user = userEvent.setup();
  await user.click(await screen.findByRole('button', { name: 'Электронная копия' }));
  await screen.findByText('Документ собран');
  await user.click(
    await within(screen.getByRole('navigation', { name: 'Оглавление ВКР' })).findByRole('button', {
      name: chapter.title,
    }),
  );

  const editor = await screen.findByRole('textbox', { name: 'Редактор chapter.tex' });
  const view = EditorView.findFromDOM(editor)!;
  expect(view.state.doc.lineAt(view.state.selection.main.head).number).toBe(2);
  await waitFor(() =>
    expect(screen.getByRole('spinbutton', { name: 'Номер страницы PDF' })).toHaveValue(3),
  );
  expect(map).toHaveBeenCalledOnce();
});

test('устаревшая сборка оставляет исходник доступным и предлагает пересобрать PDF', async () => {
  const buildId = addPdf('main');
  server.use(
    http.get('/api/v1/projects/:pid/vkr/outline/:section/page', () =>
      HttpResponse.json<Schemas['VkrPage']>({
        build_id: buildId,
        document: 'main',
        status: 'stale',
        first_page: null,
      }),
    ),
  );
  openVkr();
  await screen.findByText('Документ собран');
  await userEvent.setup().click(await screen.findByRole('button', { name: chapter.title }));
  expect(await screen.findByRole('textbox', { name: 'Редактор chapter.tex' })).toBeVisible();
  expect(await screen.findByText(/Соберите PDF, чтобы обновить страницы/)).toBeVisible();
  expect(await screen.findByRole('spinbutton', { name: 'Номер страницы PDF' })).toHaveValue(1);
});
