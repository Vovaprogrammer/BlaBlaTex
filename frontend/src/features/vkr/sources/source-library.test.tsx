import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { expect, test, vi } from 'vitest';
import { demoId, mockState, newFile } from '@/mocks/data';
import { renderApp } from '@/test/render-app';
import { server } from '@/test/server';
import type { Candidate, Lookup, Source, SourceRecord } from './source-queries';

const path = '/api/v1/projects/:pid/vkr/sources';
const filename = 'sections/analysis.tex';
const pdfPath = 'materials/article.pdf';
const record: SourceRecord = { kind: 'article', title: 'Проверяемый источник' };
const stored: Source = {
  id: 'source-id',
  method: 'manual',
  record,
  needs_review: true,
  cite_key: 'bbtsrc1',
};

function setup(initial: Source[] = []) {
  const project = mockState.current.projects.get(demoId)!;
  project.project.kind = 'vkr';
  project.project.template_slug = 'mtuci-vkr';
  project.files.set(filename, newFile(filename, '\\section{Глава}\n\nТекст проверки.\n'));
  const material = newFile(pdfPath, '', 'material');
  project.files.set(pdfPath, {
    ...material,
    info: { ...material.info, kind: 'binary', mime: 'application/pdf', version: 5 },
  });
  const items = [...initial];
  server.use(
    http.get('/api/v1/projects/:pid/vkr/outline', () =>
      HttpResponse.json({
        source_revision: 'r1',
        sections: [
          {
            section_id: 'analysis',
            kind: 'section',
            title: 'Глава',
            heading: { path: filename, start_line: 1, end_line: 1, version: 1 },
            ranges: [],
          },
        ],
        introduction: { goal: null, tasks: [] },
        incomplete: false,
      }),
    ),
    http.get(path, () => HttpResponse.json({ items })),
  );
  renderApp('/projects/' + demoId);
  return { items, project, user: userEvent.setup() };
}

async function openAdd(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: 'Источники' }));
  await user.click(await screen.findByRole('button', { name: 'Добавить источник' }));
  return within(screen.getByRole('dialog', { name: 'Добавить источник' }));
}

test('ручная карточка сохраняется, помечается для сверки и цитируется по ключу с диапазоном', async () => {
  const { user, items, project } = setup();
  const post = vi.fn(async ({ request }) => {
    const body = await request.json();
    expect(body.source).toMatchObject({ method: 'manual', record: { title: record.title } });
    items.push(stored);
    return HttpResponse.json(stored);
  });
  server.use(http.post(path, post));
  const add = await openAdd(user);
  await user.click(add.getByRole('button', { name: 'Вручную' }));
  await user.type(add.getByRole('textbox', { name: 'Название' }), record.title);
  await user.click(add.getByRole('button', { name: 'Добавить источник' }));
  expect(await screen.findByText(/Ручной ввод.*Требует сверки/)).toBeVisible();

  await user.click(screen.getByRole('button', { name: 'Оглавление' }));
  await user.click(await screen.findByRole('button', { name: 'Глава' }));
  await screen.findByRole('textbox', { name: 'Редактор ' + filename });
  await user.click(screen.getByRole('button', { name: /^Вставить$/ }));
  const insert = within(screen.getByRole('dialog', { name: 'Вставить элемент' }));
  await user.selectOptions(insert.getByRole('combobox', { name: 'Тип элемента' }), 'cite');
  await user.selectOptions(
    await insert.findByRole('combobox', { name: 'Источник из библиотеки' }),
    stored.id,
  );
  await user.type(insert.getByRole('textbox', { name: 'Страница или диапазон' }), '12–15');
  await user.click(insert.getByRole('button', { name: 'Вставить элемент' }));
  await waitFor(() => {
    expect(project.files.get(filename)?.text).toContain('\\cite[12--15]{bbtsrc1}');
    expect(project.files.get(filename)?.text).toContain('Текст проверки.');
  });
  expect(post).toHaveBeenCalledOnce();
});

test.each([
  {
    method: 'website',
    tab: 'С сайта',
    input: { method: 'website', url: 'https://example.com/article' },
  },
  { method: 'pdf', tab: 'Из PDF', input: { method: 'pdf', path: pdfPath, version: 5 } },
] as const)('источник $method добавляется после предпросмотра', async ({ method, tab, input }) => {
  const { user, items } = setup();
  const candidate: Candidate = { method, record, needs_review: true };
  const lookup = vi.fn(async ({ request }) => {
    expect(await request.json()).toEqual(input satisfies Lookup);
    return HttpResponse.json(candidate);
  });
  const create = vi.fn(async ({ request }) => {
    expect(await request.json()).toEqual({ source: input });
    const result = { ...stored, ...candidate };
    items.push(result);
    return HttpResponse.json(result);
  });
  server.use(http.post(path + '/resolve', lookup), http.post(path, create));
  const add = await openAdd(user);
  await user.click(add.getByRole('button', { name: tab }));
  if (method === 'website')
    await user.type(add.getByRole('textbox', { name: 'Адрес страницы' }), input.url);
  else await user.selectOptions(add.getByRole('combobox', { name: 'PDF из материалов' }), pdfPath);
  await user.click(add.getByRole('button', { name: 'Предпросмотр' }));
  expect(await add.findByText(record.title)).toBeVisible();
  expect(create).not.toHaveBeenCalled();
  await user.click(add.getByRole('button', { name: 'Добавить источник' }));
  expect(
    await within(screen.getByRole('region', { name: 'Библиотека источников' })).findByText(
      record.title,
    ),
  ).toBeVisible();
  expect(lookup).toHaveBeenCalledOnce();
  expect(create).toHaveBeenCalledOnce();
});

test('выбор из каталогов отправляет идентификатор и показывает частичную недоступность', async () => {
  const { user, items } = setup();
  const candidate: Candidate = {
    method: 'crossref',
    external_id: '10.1000/demo',
    record,
    needs_review: false,
  };
  server.use(
    http.get(path + '/catalog', ({ request }) => {
      expect(Object.fromEntries(new URL(request.url).searchParams)).toEqual({
        by: 'doi',
        query: '10.1000/demo',
      });
      return HttpResponse.json({ items: [candidate], unavailable: ['openalex'] });
    }),
    http.post(path, async ({ request }) => {
      expect(await request.json()).toEqual({
        source: { method: 'crossref', external_id: '10.1000/demo' },
      });
      const result = { ...stored, ...candidate };
      items.push(result);
      return HttpResponse.json(result);
    }),
  );
  const add = await openAdd(user);
  await user.selectOptions(add.getByRole('combobox', { name: 'Искать по' }), 'doi');
  await user.type(add.getByRole('textbox', { name: 'Поисковый запрос' }), '10.1000/demo');
  await user.click(add.getByRole('button', { name: 'Найти' }));
  expect(await add.findByText(/Временно недоступны: OpenAlex/)).toBeVisible();
  await user.click(await add.findByRole('button', { name: 'Добавить: ' + record.title }));
  expect(
    await within(screen.getByRole('region', { name: 'Библиотека источников' })).findByText(
      'Crossref · Статья',
    ),
  ).toBeVisible();
});
