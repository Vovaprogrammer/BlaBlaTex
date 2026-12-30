import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { expect, test, vi } from 'vitest';
import { demoId, mockState, newProject, template, timestamp, type Schemas } from '@/mocks/data';
import { failure } from '@/mocks/responses';
import { renderApp } from '@/test/render-app';
import { server } from '@/test/server';

const vkrTemplate = {
  ...template,
  slug: 'mtuci-vkr',
  title: 'ВКР МТУСИ',
  kind: 'vkr',
  discipline: null,
  fields: [],
} satisfies Schemas['TemplateDetail'];

test('мастер создаёт ВКР без руководителя и сохраняет введённые данные при отказе API', async () => {
  const project = {
    ...newProject(),
    kind: 'vkr',
    template_slug: vkrTemplate.slug,
    fields: {},
  } satisfies Schemas['ProjectOut'];
  const chat = vi.fn(() => failure(500, 'internal', 'Запрос в чат не ожидался.'));
  const expected = {
    title: 'Первая ВКР',
    template_slug: vkrTemplate.slug,
    fields: {},
    vkr: { title: { topic: 'Моделирование' } },
  };
  const create = vi.fn(async ({ request }: { request: Request }) => {
    expect(await request.json()).toEqual(expected);
    mockState.current.projects.get(demoId)!.project = project;
    return HttpResponse.json(project, { status: 201 });
  });
  server.use(
    http.get('/api/v1/templates', () => HttpResponse.json({ items: [template, vkrTemplate] })),
    http.get('/api/v1/templates/:slug', ({ params }) =>
      HttpResponse.json(params.slug === vkrTemplate.slug ? vkrTemplate : template),
    ),
    http.post('/api/v1/projects', () => failure(422, 'validation_error', 'Проверьте данные ВКР.'), {
      once: true,
    }),
    http.post('/api/v1/projects', create),
    http.post('/api/v1/projects/:pid/messages', chat),
  );
  renderApp('/projects');
  const user = userEvent.setup();
  await user.click(await screen.findByRole('button', { name: 'Новый проект' }));
  const wizard = within(await screen.findByRole('dialog', { name: 'Новый проект' }));
  const kind = wizard.getByRole('radio', { name: /^ВКР/ });
  await waitFor(() => expect(kind).toBeEnabled());
  await user.click(kind);
  await user.click(wizard.getByRole('button', { name: 'Далее' }));
  await waitFor(() => expect(wizard.getByRole('button', { name: 'Далее' })).toBeEnabled());
  await user.click(wizard.getByRole('button', { name: 'Далее' }));
  await user.type(wizard.getByRole('textbox', { name: 'Название проекта' }), expected.title);
  await user.type(wizard.getByRole('textbox', { name: 'Тема ВКР' }), expected.vkr.title.topic);
  await user.click(wizard.getByRole('button', { name: 'Далее' }));
  await user.click(wizard.getByRole('button', { name: 'Создать проект' }));
  expect(await wizard.findByRole('alert')).toHaveTextContent('Проверьте данные ВКР.');
  await user.click(wizard.getByRole('button', { name: 'Назад' }));
  expect(wizard.getByRole('textbox', { name: 'Название проекта' })).toHaveValue(expected.title);
  expect(wizard.getByRole('textbox', { name: 'Тема ВКР' })).toHaveValue(expected.vkr.title.topic);
  await user.click(wizard.getByRole('button', { name: 'Далее' }));
  await user.click(wizard.getByRole('button', { name: 'Создать проект' }));
  expect(await screen.findByRole('heading', { name: 'Рабочее окно' })).toBeInTheDocument();
  expect(create).toHaveBeenCalledOnce();
  expect(chat).not.toHaveBeenCalled();
});

async function openWorkData() {
  const project = mockState.current.projects.get(demoId)!;
  project.project = {
    ...project.project,
    kind: 'vkr',
    template_slug: vkrTemplate.slug,
    fields: {},
  };
  renderApp(`/projects/${demoId}`);
  const user = userEvent.setup();
  const open = async () => {
    fireEvent.keyDown(await screen.findByRole('button', { name: /Действия с проектом/ }), {
      key: 'Enter',
    });
    await user.click(await screen.findByRole('menuitem', { name: 'Данные работы' }));
    return within(await screen.findByRole('dialog', { name: 'Данные работы' }));
  };
  return { user, open, dialog: await open() };
}

test('в данных работы можно дописать задание и повторить сохранение черновика', async () => {
  let saved: Schemas['VkrData'] = { title: { topic: 'Существующая тема' } };
  const patch = vi.fn(async ({ request }: { request: Request }) => {
    const body: Schemas['VkrDataPatch'] = await request.json();
    expect(body).toEqual({
      expected_rows: [],
      assignment: {
        initial_data: 'Тестовый набор',
        rows: [{ question: 'Проверка', volume_percent: 12.5 }],
      },
    });
    saved = { ...saved, assignment: body.assignment ?? undefined };
    return HttpResponse.json(saved);
  });
  server.use(
    http.get('/api/v1/projects/:pid/vkr', () => HttpResponse.json(saved)),
    http.patch(
      '/api/v1/projects/:pid/vkr',
      () => failure(423, 'project_locked', 'Проект временно заблокирован.'),
      { once: true },
    ),
    http.patch('/api/v1/projects/:pid/vkr', patch),
  );
  const { user, open, dialog } = await openWorkData();
  await user.click(dialog.getByRole('button', { name: 'Задание' }));
  await user.type(
    await dialog.findByRole('textbox', { name: 'Исходные данные' }),
    'Тестовый набор',
  );
  await user.click(dialog.getByRole('button', { name: 'Добавить строку задания' }));
  await user.type(dialog.getByRole('textbox', { name: 'Вопрос 1' }), 'Проверка');
  await user.type(dialog.getByRole('spinbutton', { name: 'Объём раздела 1, %' }), '12.5');
  await user.click(dialog.getByRole('button', { name: 'Сохранить изменения' }));
  expect(await dialog.findByRole('alert')).toHaveTextContent('Проект временно заблокирован.');
  expect(dialog.getByRole('textbox', { name: 'Исходные данные' })).toHaveValue('Тестовый набор');
  await user.click(dialog.getByRole('button', { name: 'Сохранить изменения' }));
  await waitFor(() =>
    expect(screen.queryByRole('dialog', { name: 'Данные работы' })).not.toBeInTheDocument(),
  );
  expect(patch).toHaveBeenCalledOnce();
  const reopened = await open();
  expect(await reopened.findByRole('textbox', { name: 'Тема ВКР' })).toHaveValue(
    'Существующая тема',
  );
  await user.click(reopened.getByRole('button', { name: 'Задание' }));
  expect(reopened.getByRole('textbox', { name: 'Вопрос 1' })).toHaveValue('Проверка');
});

test('конфликт сохраняет черновик и исходные списки даже после обновления данных', async () => {
  const rows = [{ question: 'А' }, { question: 'Б' }];
  const consultants = [{ full_name: 'Первый' }, { full_name: 'Второй' }];
  const bodies: unknown[] = [];
  server.use(
    http.get('/api/v1/projects/:pid/vkr', () =>
      HttpResponse.json({
        title: {
          topic: bodies.length ? 'Обновлено' : 'Тема',
          consultants: bodies.length ? [] : consultants,
        },
        assignment: { rows: bodies.length ? [] : rows },
      }),
    ),
    http.patch('/api/v1/projects/:pid/vkr', async ({ request }) => {
      bodies.push(await request.json());
      return failure(409, 'vkr_conflict', 'Список уже изменён.');
    }),
  );
  const { user, dialog } = await openWorkData();
  await user.click(await dialog.findByText('Дополнительные данные титула'));
  await user.type(dialog.getByLabelText('ФИО консультанта 2'), '!');
  await user.click(dialog.getByRole('button', { name: 'Задание' }));
  await user.type(dialog.getByLabelText('Вопрос 2'), '!');
  const save = dialog.getByRole('button', { name: 'Сохранить изменения' });
  await user.click(save);
  expect(await dialog.findByRole('alert')).toHaveTextContent('Список уже изменён.');
  expect(dialog.getByLabelText('Вопрос 2')).toHaveValue('Б!');
  await user.click(dialog.getByRole('button', { name: 'Титул' }));
  await dialog.findByDisplayValue('Обновлено');
  await user.click(dialog.getByText('Дополнительные данные титула'));
  expect(dialog.getByLabelText('ФИО консультанта 2')).toHaveValue('Второй!');
  await user.type(dialog.getByLabelText('ФИО консультанта 2'), '?');
  await user.click(save);
  await dialog.findByRole('alert');
  expect(bodies).toEqual(
    ['Второй!', 'Второй!?'].map((full_name) => ({
      expected_rows: rows,
      expected_consultants: consultants,
      assignment: { rows: [rows[0], { question: 'Б!' }] },
      title: { consultants: [consultants[0], { full_name }] },
    })),
  );
});

test('отдельная позиция скана поддерживает загрузку, замену и подтверждённое удаление', async () => {
  let scan: Schemas['VkrScanOut'] | undefined;
  const remove = vi.fn(() => {
    scan = undefined;
    return new HttpResponse(null, { status: 204 });
  });
  server.use(
    http.get('/api/v1/projects/:pid/vkr', () => HttpResponse.json({})),
    http.get('/api/v1/projects/:pid/vkr/scans', () =>
      HttpResponse.json({ items: scan ? [scan] : [] }),
    ),
    http.put('/api/v1/projects/:pid/vkr/scans/title', ({ request }) => {
      expect(request.headers.get('X-CSRF-Protection')).toBe('1');
      const filename = scan ? 'new-title.pdf' : 'title.pdf';
      scan = { slot: 'title', filename, mime: 'application/pdf', size: 10, updated_at: timestamp };
      return HttpResponse.json(scan);
    }),
    http.delete('/api/v1/projects/:pid/vkr/scans/title', remove),
  );
  const { user, dialog } = await openWorkData();
  await user.click(dialog.getByRole('button', { name: 'Подписанные сканы' }));
  const input = await dialog.findByLabelText('Скан: Титул');
  expect(dialog.getAllByRole('listitem')).toHaveLength(4);
  await user.upload(input, new File(['%PDF-1.6'], 'title.pdf', { type: 'application/pdf' }));
  expect(await dialog.findByText('title.pdf')).toBeInTheDocument();
  await waitFor(() => expect(input).toBeEnabled());
  await user.upload(input, new File(['%PDF-1.7'], 'new-title.pdf', { type: 'application/pdf' }));
  expect(await dialog.findByText('new-title.pdf')).toBeInTheDocument();
  expect(dialog.queryByText('title.pdf')).not.toBeInTheDocument();
  await user.click(dialog.getByRole('button', { name: 'Удалить скан: Титул' }));
  expect(remove).not.toHaveBeenCalled();
  await user.click(dialog.getByRole('button', { name: 'Удалить скан' }));
  await waitFor(() => expect(dialog.queryByText('new-title.pdf')).not.toBeInTheDocument());
  expect(remove).toHaveBeenCalledOnce();
});
