import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { EditorView } from '@codemirror/view';
import { http, HttpResponse } from 'msw';
import { describe, expect, test } from 'vitest';
import { demoId, newFile, ownedProject, timestamp } from '@/mocks/data';
import { queueReply } from '@/mocks/chat-handlers';
import { failure } from '@/mocks/responses';
import { emitMockEvent } from '@/mocks/project-events';
import { renderApp } from '@/test/render-app';
import { server } from '@/test/server';
import type { Message, Run } from './chat-data';

describe.each([
  ['Отправить', 'messages'],
  ['Исправить сборку', 'messages'],
  ['Составить план', 'plan'],
  ['Подтвердить и написать отчёт', 'plan/confirm'],
])('%s', (action, endpoint) => {
  test.each(['успех', 'ошибка'])('ждёт сохранения main.tex: %s', async (result) => {
    const user = userEvent.setup();
    const requests: string[] = [];
    let textAtStart: string | undefined;
    let finishSave!: () => void;
    const saving = new Promise<void>((resolve) => {
      finishSave = resolve;
    });
    server.use(
      http.get('/api/v1/projects/:pid/plan', () =>
        HttpResponse.json({
          status: 'draft',
          updated_at: timestamp,
          plan: { sections: [], unassigned: [] },
        }),
      ),
      http.put('/api/v1/projects/:pid/files/main.tex', async () => {
        requests.push('PUT');
        await saving;
        if (result === 'ошибка') return failure(500, 'internal', 'Не удалось сохранить файл');
      }),
      http.post('/api/v1/projects/:pid/' + endpoint, () => {
        textAtStart = ownedProject(demoId)?.files.get('main.tex')?.text;
        requests.push('POST');
        if (endpoint === 'plan/confirm')
          return queueReply(demoId, 'Напиши отчёт по плану', 'report');
      }),
    );
    renderApp(`/projects/${demoId}`);
    await user.click(await screen.findByRole('button', { name: 'Открыть main.tex' }));
    const editor = EditorView.findFromDOM(
      await screen.findByRole('textbox', { name: 'Редактор main.tex' }),
    )!;
    const input = screen.getByRole('textbox', { name: 'Сообщение' });
    if (action === 'Отправить') fireEvent.change(input, { target: { value: 'Проверь' } });
    if (endpoint === 'plan/confirm')
      await user.click(screen.getByRole('button', { name: 'План отчёта' }));
    const button = await screen.findByRole('button', { name: action });
    await waitFor(() => expect(button).toBeEnabled());
    await act(() => editor.dispatch({ changes: { from: 0, insert: 'Правка' } }));
    try {
      await user.click(button);
      await waitFor(() => expect(requests).toEqual(['PUT']));
      expect(button).toBeDisabled();
    } finally {
      finishSave();
    }
    if (result === 'ошибка') {
      await screen.findByText('Сначала сохраните файлы или разрешите конфликт.');
      expect(requests).toEqual(['PUT']);
      expect(editor.state.doc.toString()).toMatch(/^Правка/);
      if (action === 'Отправить') expect(input).toHaveValue('Проверь');
    } else {
      await waitFor(() => expect(requests).toEqual(['PUT', 'POST']));
      expect(textAtStart).toMatch(/^Правка/);
    }
  });
});

test('Shift+Enter добавляет строку, Enter отправляет, остановка завершает текущий ответ', async () => {
  const user = userEvent.setup();
  renderApp(`/projects/${demoId}`);
  const input = await screen.findByRole('textbox', { name: 'Сообщение' });
  await screen.findByText('Опишите, что нужно сделать с документом.');
  input.focus();
  await user.keyboard('Первая строка{Shift>}{Enter}{/Shift}Вторая строка');
  expect(input).toHaveValue('Первая строка\nВторая строка');
  await user.keyboard('{Enter}');
  const list = within(screen.getByRole('region', { name: 'Сообщения' }));
  expect(await list.findByText('Первая строка Вторая строка')).toBeInTheDocument();
  const stop = await within(screen.getByRole('region', { name: 'Чат с помощником' })).findByRole(
    'button',
    { name: 'Остановить' },
  );
  expect(input).toHaveValue('');
  await user.click(stop);
  expect(await screen.findByRole('button', { name: 'Отправить' })).toBeDisabled();
  expect(await list.findByText('Ответ остановлен.')).toBeInTheDocument();
});

test('исправление сборки отправляется сразу и сохраняет черновик с вложением', async () => {
  const uploaded = newFile('materials/черновик.txt', 'данные', 'material');
  server.use(
    http.post('/api/v1/projects/:pid/upload', () =>
      HttpResponse.json({ items: [uploaded.info] }, { status: 201 }),
    ),
  );
  const user = userEvent.setup();
  renderApp(`/projects/${demoId}`);
  await screen.findByText('Опишите, что нужно сделать с документом.');
  const form = await screen.findByRole('form', { name: 'Написать сообщение' });
  const input = within(form).getByRole('textbox');
  input.focus();
  await user.keyboard('Черновик');
  expect(input).toHaveValue('Черновик');
  const picker = form.querySelector<HTMLInputElement>('input[type=file]');
  if (!picker) throw new Error('В чате нет поля загрузки файлов');
  await user.upload(picker, new File(['данные'], 'черновик.txt', { type: 'text/plain' }));
  const attachment = await within(form).findByRole('button', {
    name: 'Убрать из сообщения: materials/черновик.txt',
  });
  const quickAction = screen.getByRole('button', { name: 'Исправить сборку' });
  await waitFor(() => expect(quickAction).toBeEnabled());
  expect(input).toHaveValue('Черновик');
  await user.click(quickAction);
  expect(
    await screen.findByText(
      'Исправь ошибки сборки отчёта. Сохрани текст и рисунки, затем сообщи, собрался ли PDF и что потребовалось изменить.',
    ),
  ).toBeInTheDocument();
  expect(quickAction).toBeDisabled();
  expect(screen.getByRole('button', { name: 'Сократить раздел' })).toBeDisabled();
  expect(input).toHaveValue('Черновик');
  expect(attachment).toBeInTheDocument();
});

test.each([
  {
    action: 'Сократить раздел',
    text: 'Сократи раздел «Цель работы (main.tex)» до одного абзаца. Сохрани результаты, единицы и ссылки на материалы.',
  },
  {
    action: 'Добавить таблицу',
    fileLabel: 'Материал',
    file: 'materials/опыт/результаты.csv',
    text: 'Добавь в раздел «Цель работы (main.tex)» таблицу по файлу «materials/опыт/результаты.csv». Возьми названия столбцов, значения и единицы из файла. Если чего-то не хватает, спроси меня.',
  },
  {
    action: 'Вставить скриншот',
    fileLabel: 'Изображение',
    file: 'materials/опыт/схема.png',
    text: 'Вставь «materials/опыт/схема.png» в раздел «Цель работы (main.tex)». Подпиши только то, что видно на изображении. Если файл недоступен или текст не читается, сообщи мне.',
  },
  {
    action: 'Объяснить проще',
    text: 'Перепиши раздел «Цель работы (main.tex)» более простым языком. Сохрани шаги решения, числа и выводы. Если вывод не подтверждён материалами, спроси меня о нём в чате.',
  },
])(
  '$action отправляет сообщение с выбранными путями',
  async ({ action, fileLabel, file, text }) => {
    const project = ownedProject(demoId);
    const csv = newFile('materials/опыт/результаты.csv', 'x,y\n1,2', 'material');
    const image = newFile('materials/опыт/схема.png', '', 'material');
    image.info = { ...image.info, kind: 'binary', mime: 'image/png' };
    project?.files.set(csv.info.path, csv);
    project?.files.set(image.info.path, image);

    const user = userEvent.setup();
    renderApp(`/projects/${demoId}`);
    const button = await screen.findByRole('button', { name: action });
    await waitFor(() => expect(button).toBeEnabled());
    await user.click(button);
    const dialog = within(await screen.findByRole('dialog', { name: action }));
    const submit = dialog.getByRole('button', { name: 'Отправить запрос' });
    expect(submit).toBeDisabled();
    await dialog.findByRole('option', { name: 'Цель работы' });
    await user.selectOptions(dialog.getByRole('combobox', { name: 'Раздел' }), 'goal');
    if (fileLabel && file) {
      expect(submit).toBeDisabled();
      await dialog.findByRole('option', { name: file });
      expect(dialog.queryByRole('option', { name: 'main.tex' })).not.toBeInTheDocument();
      if (fileLabel === 'Изображение') {
        expect(dialog.queryByRole('option', { name: csv.info.path })).not.toBeInTheDocument();
      }
      await user.selectOptions(dialog.getByRole('combobox', { name: fileLabel }), file);
    }
    await user.click(submit);
    expect(await screen.findByText(text)).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: action })).not.toBeInTheDocument(),
    );
  },
);

test('отмена выбора закрывает окно и возвращает фокус на быстрое действие', async () => {
  const user = userEvent.setup();
  renderApp(`/projects/${demoId}`);
  const button = await screen.findByRole('button', { name: 'Добавить таблицу' });
  await waitFor(() => expect(button).toBeEnabled());
  await user.click(button);
  const dialog = within(await screen.findByRole('dialog', { name: 'Добавить таблицу' }));
  expect(
    await dialog.findByRole('option', { name: 'Нет загруженных материалов' }),
  ).toBeInTheDocument();
  await user.click(dialog.getByRole('button', { name: 'Отмена' }));
  await waitFor(() => expect(button).toHaveFocus());
  expect(screen.queryByRole('dialog', { name: 'Добавить таблицу' })).not.toBeInTheDocument();
  expect(screen.getByText('Опишите, что нужно сделать с документом.')).toBeInTheDocument();
});

test('ошибка отправки показана рядом с полем и сохраняет черновик', async () => {
  server.use(
    http.post('/api/v1/projects/:pid/messages', () =>
      failure(500, 'internal', 'Очередь временно недоступна'),
    ),
  );
  renderApp(`/projects/${demoId}`);
  const user = userEvent.setup();
  const composer = within(await screen.findByRole('form', { name: 'Написать сообщение' }));
  const input = composer.getByRole('textbox');
  await screen.findByText('Опишите, что нужно сделать с документом.');
  input.focus();
  await user.keyboard('Мой черновик{Enter}');
  expect(await composer.findByRole('alert')).toHaveTextContent('Очередь временно недоступна');
  expect(input).toHaveValue('Мой черновик');
});

test('при исчерпании квоты обновляет расход и даёт открыть настройки без потери сообщения', async () => {
  const resets_at = '2026-11-15T21:00:00Z';
  let used = 12;
  server.use(
    http.get('/api/v1/usage', () =>
      HttpResponse.json({ tokens_used: used, tokens_limit: 100, resets_at, own_key: false }),
    ),
    http.post('/api/v1/projects/:pid/messages', () => {
      used = 100;
      return failure(429, 'quota_exceeded', 'Дневной лимит ИИ исчерпан.', { resets_at });
    }),
  );
  renderApp(`/projects/${demoId}`);
  const indicator = await screen.findByRole('link', { name: /^ИИ · Осталось 88 токенов/ });
  expect(indicator).toHaveAttribute('target', '_blank');
  await screen.findByText('Опишите, что нужно сделать с документом.');
  const user = userEvent.setup();
  const composer = within(await screen.findByRole('form', { name: 'Написать сообщение' }));
  const input = composer.getByRole('textbox');
  input.focus();
  await user.keyboard('Мой черновик');
  expect(input).toHaveValue('Мой черновик');
  await user.keyboard('{Enter}');
  const alert = await composer.findByRole('alert');
  expect(alert).toHaveTextContent('Дневной лимит ИИ исчерпан.');
  const settings = within(alert).getByRole('link', { name: /Открыть настройки ключа ИИ/ });
  expect(settings).toHaveAttribute('href', '/settings#llm-key');
  expect(settings).toHaveAttribute('target', '_blank');
  expect(input).toHaveValue('Мой черновик');
  expect(await screen.findByRole('link', { name: /^ИИ · Осталось 0 токенов/ })).toBeInTheDocument();
});

const run: Run = {
  id: '00000000-0000-4000-8000-000000000010',
  kind: 'chat',
  status: 'running',
  message_id: '00000000-0000-4000-8000-000000000011',
  changeset_id: '00000000-0000-4000-8000-000000000012',
  created_at: timestamp,
  finished_at: null,
  error: null,
};
const assistant = (text: string, seq: number, status: Message['status'] = 'running'): Message => ({
  id: run.message_id,
  run_id: run.id,
  role: 'assistant',
  status,
  created_at: timestamp,
  parts: [{ type: 'text', text }],
  seq,
});
const delta = (seq: number, text: string) =>
  act(() =>
    emitMockEvent(demoId, {
      event: 'run.delta',
      data: { run_id: run.id, message_id: run.message_id, seq, text },
    }),
  );

test('лента отображает Markdown и формулы, применяет только новые события и сверяет итог с сервером', async () => {
  let item = assistant('**Итог:** $x^2$.', 1);
  server.use(
    http.get('/api/v1/projects/:pid/messages', () =>
      HttpResponse.json({
        items: [item],
        has_more: false,
        active_run: item.status === 'done' ? null : run,
      }),
    ),
  );
  renderApp(`/projects/${demoId}`);
  const list = within(await screen.findByRole('region', { name: 'Сообщения' }));
  const bold = await list.findByText('Итог:');
  expect(bold.tagName).toBe('STRONG');
  expect(bold.closest('article')?.querySelector('.katex')).toBeInTheDocument();
  await screen.findByText('Обновления подключены');
  await delta(1, 'Повтор');
  await delta(2, '\n\nПромежуточный ответ');
  expect(await list.findByText('Промежуточный ответ')).toBeInTheDocument();
  expect(list.queryByText(/Повтор/)).not.toBeInTheDocument();

  item = assistant('Окончательный ответ', 2, 'done');
  await act(() =>
    emitMockEvent(demoId, {
      event: 'run.finished',
      data: {
        run_id: run.id,
        status: 'done',
        changeset_id: run.changeset_id,
        usage: { tokens_in: 0, tokens_out: 0 },
      },
    }),
  );
  expect(await list.findByText('Окончательный ответ')).toBeInTheDocument();
  expect(list.queryByText('Промежуточный ответ')).not.toBeInTheDocument();
});

test('пропуск события восстанавливается из снимка без повторения текста', async () => {
  let item = assistant('Начало.', 1);
  server.use(
    http.get('/api/v1/projects/:pid/messages', () =>
      HttpResponse.json({
        items: [item],
        has_more: false,
        active_run: run,
      }),
    ),
  );
  renderApp(`/projects/${demoId}`);
  await screen.findByText('Начало.');
  await screen.findByText('Обновления подключены');
  item = assistant('Начало. Середина.', 2);
  await delta(3, ' Конец.');
  await waitFor(() => expect(screen.getByText('Начало. Середина. Конец.')).toBeInTheDocument());
});

test('при повторном открытии восстанавливается работающий ответ, сборка и итоговая ошибка', async () => {
  let item = assistant('Часть ответа.', 0);
  server.use(
    http.get('/api/v1/projects/:pid/messages', () =>
      HttpResponse.json({
        items: [item],
        has_more: false,
        active_run: item.status === 'failed' ? null : run,
      }),
    ),
  );
  const first = renderApp(`/projects/${demoId}`);
  await screen.findByText('Думает…');
  first.unmount();
  renderApp(`/projects/${demoId}`);
  await within(await screen.findByRole('region', { name: 'Блокировка файлов' })).findByRole(
    'button',
    { name: 'Остановить' },
  );
  await screen.findByText('Обновления подключены');
  await act(() =>
    emitMockEvent(demoId, {
      event: 'run.tool_call',
      data: {
        run_id: run.id,
        call_id: 'compile-1',
        seq: 1,
        tool: 'compile',
        summary: 'Собираем документ',
      },
    }),
  );
  expect(await screen.findByText('Собирает PDF…')).toBeInTheDocument();
  const card = screen.getByText('Собираем документ');
  expect(card.closest('details')).not.toHaveAttribute('open');
  await userEvent.setup().click(card);
  expect(card.closest('details')).toHaveAttribute('open');
  await act(() =>
    emitMockEvent(demoId, {
      event: 'run.tool_result',
      data: {
        run_id: run.id,
        call_id: 'compile-1',
        seq: 2,
        ok: false,
        summary: 'Ошибка сборки',
      },
    }),
  );
  expect(await screen.findByText('Думает…')).toBeInTheDocument();
  expect(await screen.findByText('Ошибка сборки')).toBeVisible();
  item = {
    ...item,
    seq: 2,
    status: 'failed',
    parts: [...item.parts, { type: 'error', text: 'Сборка прервана.' }],
  };
  await act(() =>
    emitMockEvent(demoId, {
      event: 'run.finished',
      data: {
        run_id: run.id,
        status: 'failed',
        changeset_id: run.changeset_id,
        usage: { tokens_in: 0, tokens_out: 0 },
      },
    }),
  );
  const list = within(screen.getByRole('region', { name: 'Сообщения' }));
  expect(await list.findByRole('alert')).toHaveTextContent('Сборка прервана.');
  expect(screen.queryByRole('button', { name: 'Остановить' })).not.toBeInTheDocument();
});

test('история запрашивает предыдущую страницу по ID и добавляет её перед текущей', async () => {
  const newer = assistant('Новое сообщение', 0, 'done');
  const older = { ...newer, id: 'older', parts: [{ type: 'text', text: 'Раннее сообщение' }] };
  let cursor: string | null = null;
  server.use(
    http.get('/api/v1/projects/:pid/messages', ({ request }) => {
      const before = new URL(request.url).searchParams.get('before');
      if (before) cursor = before;
      return HttpResponse.json({
        items: before === newer.id ? [older] : [newer],
        has_more: !before,
        active_run: null,
      });
    }),
  );
  renderApp(`/projects/${demoId}`);
  const list = within(await screen.findByRole('region', { name: 'Сообщения' }));
  await userEvent
    .setup()
    .click(await list.findByRole('button', { name: 'Показать более ранние сообщения' }));
  await list.findByText('Раннее сообщение');
  expect(cursor).toBe(newer.id);
  expect(list.getAllByRole('article').map((article) => article.textContent)).toEqual([
    expect.stringContaining('Раннее сообщение'),
    expect.stringContaining('Новое сообщение'),
  ]);
  expect(
    list.queryByRole('button', { name: 'Показать более ранние сообщения' }),
  ).not.toBeInTheDocument();
});
