import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { EditorView } from '@codemirror/view';
import { http, HttpResponse } from 'msw';
import { expect, test, vi } from 'vitest';
import { renderApp } from '@/test/render-app';
import { server } from '@/test/server';
import { demoId, mockState, type Schemas } from '@/mocks/data';
import { failure } from '@/mocks/responses';
import { emitMockEvent } from '@/mocks/project-events';
import { buildKeys } from './pdf-queries';

function history(success = true) {
  const old: Schemas['BuildOut'] = {
    id: 'previous',
    project_id: demoId,
    document: 'main',
    status: 'ok',
    has_pdf: true,
    engine: 'xelatex',
    pages: 3,
    errors: [],
    warnings_count: 0,
    duration_ms: 100,
    created_at: '2026-01-01T00:00:00Z',
  };
  const failed: Schemas['BuildOut'] = {
    ...old,
    id: 'failed',
    status: 'error',
    has_pdf: false,
    pages: null,
    created_at: '2026-01-02T00:00:00Z',
    errors: [
      {
        file: 'main.tex',
        line: 3,
        message: 'Неизвестная команда',
        severity: 'error',
        context: '3: \\badcommand',
      },
    ],
  };
  if (success) mockState.current.builds.set(old.id, old);
  mockState.current.builds.set(failed.id, failed);
  return { old, failed };
}

test('при повторном открытии после ошибки восстанавливается последний успешный PDF', async () => {
  const { old } = history();
  const first = renderApp(`/projects/${demoId}`);
  await screen.findByText('Показан PDF предыдущей сборки.');
  first.unmount();
  first.client.clear();
  const reopened = renderApp(`/projects/${demoId}`);
  await screen.findByText('Не удалось собрать документ');
  await waitFor(() => expect(screen.getByRole('button', { name: 'Скачать PDF' })).toBeEnabled());
  expect(reopened.client.getQueryData(buildKeys.successful(demoId))).toMatchObject({ id: old.id });
  expect(screen.getByText(/Неизвестная команда/)).toBeInTheDocument();
  await waitFor(() =>
    expect(screen.getByRole('spinbutton', { name: 'Номер страницы PDF' })).toHaveAttribute(
      'max',
      '3',
    ),
  );
});

test('Ctrl+клик переводит координаты показанного PDF в пункты и открывает строку исходника', async () => {
  const { old } = history();
  mockState.current.projects.get(demoId)!.files.get('main.tex')!.text = 'Первая\nВторая\nТретья';
  const lookup = vi.fn(({ request, params }) => {
    const query = new URL(request.url).searchParams;
    expect(params.bid).toBe(old.id);
    expect(Object.fromEntries(query)).toEqual({ page: '1', x: '120', y: '240' });
    return HttpResponse.json({ source: { path: 'main.tex', line: 2 } });
  });
  server.use(http.get('/api/v1/builds/:bid/synctex/edit', lookup));
  renderApp(`/projects/${demoId}`);
  await screen.findByText('Содержимое PDF: страница 1');
  const page = await screen.findByLabelText('Страница 1');
  await waitFor(() => expect(page).toHaveAttribute('title', 'Ctrl+клик — перейти к исходнику'));
  vi.spyOn(page, 'getBoundingClientRect').mockReturnValue(new DOMRect(100, 50, 300, 400));
  fireEvent.click(page, { clientX: 160, clientY: 170 });
  expect(lookup).not.toHaveBeenCalled();
  fireEvent.click(page, { ctrlKey: true, clientX: 160, clientY: 170 });

  const editor = await screen.findByRole('textbox', { name: 'Редактор main.tex' });
  const view = EditorView.findFromDOM(editor)!;
  expect(view.state.doc.lineAt(view.state.selection.main.head).number).toBe(2);
  expect(editor).toHaveFocus();
  expect(lookup).toHaveBeenCalledTimes(1);
});

test('Ctrl+клик без исходника оставляет пользователя в PDF', async () => {
  history();
  const lookup = vi.fn(() => HttpResponse.json({ source: null }));
  server.use(http.get('/api/v1/builds/:bid/synctex/edit', lookup));
  renderApp(`/projects/${demoId}`);
  await screen.findByText('Содержимое PDF: страница 1');
  const page = await screen.findByLabelText('Страница 1');
  await waitFor(() => expect(page).toHaveAttribute('title', 'Ctrl+клик — перейти к исходнику'));
  vi.spyOn(page, 'getBoundingClientRect').mockReturnValue(new DOMRect(0, 0, 300, 400));
  fireEvent.click(page, { ctrlKey: true, clientX: 10, clientY: 20 });
  await waitFor(() => expect(lookup).toHaveBeenCalledOnce());
  expect(screen.getByRole('tab', { name: 'PDF' })).toHaveAttribute('aria-selected', 'true');
});

test('остановка курсора подсвечивает строку в PDF, учитывает масштаб и переиспользует ответ', async () => {
  const { old } = history();
  mockState.current.projects.get(demoId)!.files.get('main.tex')!.text = 'Первая\nВторая\nТретья';
  const lookup = vi.fn(({ request, params }) => {
    expect(params.bid).toBe(old.id);
    expect(Object.fromEntries(new URL(request.url).searchParams)).toEqual({
      path: 'main.tex',
      line: '3',
    });
    return HttpResponse.json({ boxes: [{ page: 1, x: 30, y: 120, width: 60, height: 12 }] });
  });
  server.use(http.get('/api/v1/builds/:bid/synctex/view', lookup));
  const user = userEvent.setup();
  renderApp(`/projects/${demoId}?file=main.tex&line=1`);

  const moveToThirdLine = async () => {
    const element = await screen.findByRole('textbox', { name: 'Редактор main.tex' });
    const view = EditorView.findFromDOM(element)!;
    await act(() => {
      view.dispatch({ selection: { anchor: view.state.doc.line(2).from } });
      view.dispatch({ selection: { anchor: view.state.doc.line(3).from } });
    });
  };
  await moveToThirdLine();
  await user.click(screen.getByRole('tab', { name: 'PDF' }));
  const highlight = () =>
    screen.queryByLabelText('Страница 1')?.querySelector('[data-synctex-highlight]');
  await waitFor(() => expect(highlight()).toBeInTheDocument());
  expect(lookup).toHaveBeenCalledOnce();
  await user.selectOptions(screen.getByRole('combobox', { name: 'Масштаб PDF' }), '1');
  expect(highlight()).toHaveStyle({ left: '29.75px', width: '59.5px' });

  await user.click(screen.getByRole('tab', { name: 'main.tex' }));
  await moveToThirdLine();
  await user.click(screen.getByRole('tab', { name: 'PDF' }));
  await waitFor(() => expect(highlight()).toBeInTheDocument());
  expect(lookup).toHaveBeenCalledOnce();

  await user.click(screen.getByRole('button', { name: 'Открыть meta.tex' }));
  await screen.findByRole('textbox', { name: 'Редактор meta.tex' });
  await user.click(screen.getByRole('tab', { name: 'PDF' }));
  await screen.findByText('Содержимое PDF: страница 1');
  expect(highlight()).toBeNull();
});

test('новая сборка заменяет подсветку, ответ 429 пропускается', async () => {
  const { old } = history();
  const lookup = vi.fn(({ params }) =>
    params.bid === old.id
      ? HttpResponse.json({ boxes: [{ page: 1, x: 30, y: 120, width: 60, height: 12 }] })
      : failure(429, 'rate_limited', 'Слишком много запросов SyncTeX.'),
  );
  server.use(http.get('/api/v1/builds/:bid/synctex/view', lookup));
  const { client } = renderApp(`/projects/${demoId}?file=main.tex&line=1`);
  const user = userEvent.setup();
  await screen.findByRole('textbox', { name: 'Редактор main.tex' });
  await user.click(screen.getByRole('tab', { name: 'PDF' }));
  const highlight = () =>
    screen.queryByLabelText('Страница 1')?.querySelector('[data-synctex-highlight]');
  await waitFor(() => expect(highlight()).toBeInTheDocument());

  const newer = { ...old, id: 'newer', created_at: '2026-01-03T00:00:00Z' };
  mockState.current.builds.set(newer.id, newer);
  await act(() => client.invalidateQueries({ queryKey: buildKeys.latest(demoId) }));
  await waitFor(() =>
    expect(lookup.mock.calls.map(([args]) => args.params.bid)).toEqual([old.id, newer.id]),
  );
  expect(highlight()).toBeNull();
  expect(screen.queryByText('Слишком много запросов SyncTeX.')).not.toBeInTheDocument();
});

test('404 последней успешной сборки оставляет ошибки и пустой просмотрщик', async () => {
  history(false);
  await open();
  await screen.findByText('Не удалось собрать документ');
  expect(screen.getByRole('button', { name: 'Скачать PDF' })).toBeDisabled();
  expect(screen.queryByText('Показан PDF предыдущей сборки.')).not.toBeInTheDocument();
  expect(screen.getByRole('heading', { name: 'PDF пока нет' })).toBeInTheDocument();
});

test('сбой обновления PDF сохраняет предпросмотр и позволяет повторить загрузку', async () => {
  const { old } = history();
  const { client } = renderApp(`/projects/${demoId}`);
  const page = await screen.findByRole('spinbutton', { name: 'Номер страницы PDF' });
  server.use(http.get('/api/v1/builds/:bid/pdf', () => failure(500, 'internal', 'PDF недоступен')));
  await act(() => client.invalidateQueries({ queryKey: buildKeys.pdf(old.id) }));
  expect(await screen.findByText(/PDF недоступен/)).toHaveTextContent(
    'Показан ранее загруженный PDF.',
  );
  expect(page).toBeInTheDocument();
  server.resetHandlers();
  await userEvent.setup().click(screen.getByRole('button', { name: 'Повторить загрузку PDF' }));
  await waitFor(() => expect(screen.queryByText(/PDF недоступен/)).not.toBeInTheDocument());
  expect(screen.getByRole('spinbutton', { name: 'Номер страницы PDF' })).toBeInTheDocument();
});

test('сбой поиска предыдущего PDF повторяется отдельно от статуса последней сборки', async () => {
  history();
  let fail = true;
  server.use(
    http.get('/api/v1/projects/:pid/builds/latest', ({ request }) => {
      if (fail && new URL(request.url).searchParams.get('status') === 'ok')
        return failure(500, 'internal', 'Предыдущий PDF временно недоступен');
    }),
  );
  await open();
  await screen.findByText('Предыдущий PDF временно недоступен');
  fail = false;
  await userEvent
    .setup()
    .click(screen.getByRole('button', { name: 'Повторить поиск предыдущего PDF' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Скачать PDF' })).toBeEnabled());
  expect(screen.getByText('Не удалось собрать документ')).toBeInTheDocument();
});

test('событие обновляет успешный PDF, даже если последняя сборка всё ещё с ошибкой', async () => {
  history(false);
  const { client } = renderApp(`/projects/${demoId}`);
  await screen.findByText('Не удалось собрать документ');
  const { old } = history();
  await act(() =>
    emitMockEvent(demoId, {
      event: 'build.finished',
      data: { build_id: old.id, document: 'main', status: 'ok', pages: 3, errors_count: 0 },
    }),
  );
  await waitFor(() => expect(screen.getByRole('button', { name: 'Скачать PDF' })).toBeEnabled());
  expect(client.getQueryData(buildKeys.successful(demoId))).toMatchObject({ id: old.id });
});

async function open() {
  renderApp(`/projects/${demoId}`);
  const button = await screen.findByRole('button', { name: 'Собрать PDF' });
  await waitFor(() => expect(button).toBeEnabled());
  return userEvent.setup();
}
test('фоновая сборка проходит очередь, показывает PDF и включает скачивание', async () => {
  const user = await open();
  expect(screen.getByRole('button', { name: 'Скачать PDF' })).toBeDisabled();
  await user.click(screen.getByRole('button', { name: 'Собрать PDF' }));
  expect(await screen.findByText('Собираем документ…')).toBeInTheDocument();
  await screen.findByText('Документ собран', {}, { timeout: 6000 });
  await waitFor(() => expect(screen.getByRole('button', { name: 'Скачать PDF' })).toBeEnabled());
  expect(screen.getByRole('spinbutton', { name: 'Номер страницы PDF' })).toHaveAttribute(
    'max',
    '3',
  );
});
test('сборка сначала сохраняет введённую правку, не ожидая debounce', async () => {
  const user = await open();
  await user.click(screen.getByRole('button', { name: 'Открыть main.tex' }));
  const editor = EditorView.findFromDOM(
    await screen.findByRole('textbox', { name: 'Редактор main.tex' }),
  )!;
  let textAtBuild = '';
  server.use(
    http.post(/\/projects\/[^/]+\/builds$/, () => {
      textAtBuild = mockState.current.projects.get(demoId)!.files.get('main.tex')!.text!;
    }),
  );
  await act(() =>
    editor.dispatch({
      changes: { from: 0, to: editor.state.doc.length, insert: 'Правка перед сборкой' },
    }),
  );
  await user.click(screen.getByRole('button', { name: 'Собрать PDF' }));
  await waitFor(() => expect(textAtBuild).toBe('Правка перед сборкой'));
});
test('ошибка опроса показывается и повтор возобновляет ожидание сборки', async () => {
  const user = await open();
  server.use(
    http.get(/\/builds\/[^/]+$/, () => failure(500, 'internal', 'Состояние временно недоступно')),
  );
  await user.click(screen.getByRole('button', { name: 'Собрать PDF' }));
  expect(await screen.findByRole('alert')).toHaveTextContent('Состояние временно недоступно');
  server.resetHandlers();
  await user.click(screen.getByRole('button', { name: 'Обновить состояние сборки' }));
  await screen.findByText('Документ собран', {}, { timeout: 6000 });
});
test('неудачная новая сборка сохраняет прежний PDF', async () => {
  const old: Schemas['BuildOut'] = {
    id: 'old',
    project_id: demoId,
    document: 'main',
    status: 'ok',
    has_pdf: true,
    engine: 'xelatex',
    pages: 3,
    errors: [],
    warnings_count: 0,
    duration_ms: 1,
    created_at: '2026-01-01T00:00:00Z',
  };
  mockState.current.builds.set(old.id, old);
  const user = await open();
  await screen.findByRole('spinbutton', { name: 'Номер страницы PDF' });
  server.use(
    http.post(/\/projects\/[^/]+\/builds$/, () => {
      const failed: Schemas['BuildOut'] = { ...old, id: 'failed', status: 'error', has_pdf: false };
      mockState.current.builds.set(failed.id, failed);
      return HttpResponse.json(failed, { status: 202 });
    }),
  );
  await user.click(screen.getByRole('button', { name: 'Собрать PDF' }));
  await screen.findByText('Не удалось собрать документ');
  expect(screen.getByText('Показан PDF предыдущей сборки.')).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Скачать PDF' })).toBeEnabled();
});

test('обновление замечает новую сборку другого клиента после собственной сборки', async () => {
  const user = await open();
  await user.click(screen.getByRole('button', { name: 'Собрать PDF' }));
  await screen.findByText('Документ собран', {}, { timeout: 6000 });
  const previous = [...mockState.current.builds.values()].at(-1)!;
  mockState.current.builds.set('external', {
    ...previous,
    id: 'external',
    status: 'timeout',
    has_pdf: false,
  });
  await user.click(screen.getByRole('button', { name: 'Обновить состояние сборки' }));
  expect(await screen.findByText('Время сборки истекло')).toBeInTheDocument();
});

test('ошибка сохранения запрещает сборку старого текста', async () => {
  const user = await open();
  await user.click(screen.getByRole('button', { name: 'Открыть main.tex' }));
  const editor = EditorView.findFromDOM(
    await screen.findByRole('textbox', { name: 'Редактор main.tex' }),
  )!;
  let starts = 0;
  server.use(
    http.put(/\/files\/main.tex$/, () => failure(500, 'internal', 'Не удалось сохранить файл')),
    http.post(/\/projects\/[^/]+\/builds$/, () => {
      starts++;
    }),
  );
  await act(() =>
    editor.dispatch({
      changes: { from: 0, to: editor.state.doc.length, insert: 'Несохранённый текст' },
    }),
  );
  await user.click(screen.getByRole('button', { name: 'Собрать PDF' }));
  await waitFor(() => expect(screen.getByRole('button', { name: 'Собрать PDF' })).toBeDisabled());
  expect(starts).toBe(0);
  expect(editor.state.doc.toString()).toBe('Несохранённый текст');
});
