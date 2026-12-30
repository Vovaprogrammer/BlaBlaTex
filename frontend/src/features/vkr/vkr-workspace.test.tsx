import { EditorView } from '@codemirror/view';
import { act, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { afterEach, expect, test, vi } from 'vitest';
import { demoId, mockState, newFile, timestamp, type Schemas } from '@/mocks/data';
import { renderApp } from '@/test/render-app';
import { server } from '@/test/server';
import { defensePaths } from './vkr-queries';

afterEach(() => vi.restoreAllMocks());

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

function addFigure() {
  const project = mockState.current.projects.get(demoId)!;
  const figure = newFile('materials/figure.png', '', 'material');
  project.files.set(figure.info.path, {
    ...figure,
    info: { ...figure.info, kind: 'binary', mime: 'image/png' },
  });
  return figure.info.path;
}

test('восстановление раздатки с готовым текстом слайдов не предлагает выбрать рисунки', async () => {
  const project = mockState.current.projects.get(demoId)!;
  addFigure();
  for (const path of [defensePaths.slides, defensePaths.slide_content, defensePaths.speech])
    project.files.set(path, newFile(path, 'Черновик'));
  server.use(
    http.post('/api/v1/projects/:pid/vkr/defense', async ({ request }) => {
      expect(await request.json()).toEqual({ figure_paths: [] });
      project.files.set(defensePaths.handout, newFile(defensePaths.handout, 'Раздатка'));
      return HttpResponse.json<Schemas['DefenseMaterials']>(defensePaths);
    }),
  );
  openVkr();
  const user = userEvent.setup();
  await user.click(await screen.findByRole('button', { name: 'Восстановить материалы' }));
  const dialog = within(screen.getByRole('dialog', { name: 'Материалы к защите' }));
  expect(dialog.queryByText('Рисунки для слайдов')).not.toBeInTheDocument();
  expect(dialog.queryByRole('checkbox')).not.toBeInTheDocument();
  await user.click(dialog.getByRole('button', { name: 'Создать каркас' }));
  expect(await screen.findByRole('button', { name: 'Раздатка' })).toBeVisible();
});

test('каркас открывает документы защиты, доклад скачивается после сохранения правок', async () => {
  const project = mockState.current.projects.get(demoId)!;
  const figurePath = addFigure();
  const create = vi.fn(async ({ request }) => {
    expect(await request.json()).toEqual({ figure_paths: [figurePath] });
    for (const path of Object.values(defensePaths))
      project.files.set(path, newFile(path, 'Черновик'));
    return HttpResponse.json<Schemas['DefenseMaterials']>(defensePaths);
  });
  const download = vi.fn(() => {
    expect(project.files.get(defensePaths.speech)?.text).toBe('Готовый доклад');
    return HttpResponse.text('Готовый доклад', {
      headers: { 'Content-Disposition': 'attachment; filename="speech.md"' },
    });
  });
  const saveDownload = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
    this: HTMLAnchorElement,
  ) {
    saveDownload(this.download);
  });
  server.use(
    http.post('/api/v1/projects/:pid/vkr/defense', create),
    http.get('/api/v1/projects/:pid/vkr/defense/speech', download),
  );
  openVkr();
  const user = userEvent.setup();
  const documents = within(await screen.findByRole('group', { name: 'Документы ВКР' }));
  expect(documents.queryByRole('button', { name: 'Презентация' })).not.toBeInTheDocument();
  expect(documents.queryByRole('button', { name: 'Раздатка' })).not.toBeInTheDocument();
  await user.click(await screen.findByRole('button', { name: 'Сделать презентацию' }));
  const dialog = within(screen.getByRole('dialog', { name: 'Материалы к защите' }));
  await user.click(dialog.getByRole('checkbox', { name: figurePath }));
  await user.click(dialog.getByRole('button', { name: 'Создать каркас' }));
  const slides = await documents.findByRole('button', { name: 'Презентация' });
  await waitFor(() => expect(slides).toHaveAttribute('aria-pressed', 'true'));
  expect(create).toHaveBeenCalledOnce();
  const handout = documents.getByRole('button', { name: 'Раздатка' });
  await user.click(handout);
  await user.click(await screen.findByRole('button', { name: 'Собрать PDF' }));
  await waitFor(() =>
    expect([...mockState.current.builds.values()]).toEqual([
      expect.objectContaining({ document: 'handout' }),
    ]),
  );
  await user.click(await screen.findByRole('button', { name: /^Доклад$/ }));
  const editor = await screen.findByRole('textbox', { name: 'Редактор defense/speech.md' });
  const view = EditorView.findFromDOM(editor)!;
  await act(() =>
    view.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: 'Готовый доклад' } }),
  );
  await user.click(screen.getByRole('button', { name: 'Скачать доклад' }));
  await waitFor(() => expect(saveDownload).toHaveBeenCalledWith('speech.md'));
  expect(download).toHaveBeenCalledOnce();
});
