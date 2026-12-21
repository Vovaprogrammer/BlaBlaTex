import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { EditorView } from '@codemirror/view';
import { http, HttpResponse } from 'msw';
import { expect, test, vi } from 'vitest';
import { demoId, mockState, newFile, timestamp } from '@/mocks/data';
import { emitMockEvent } from '@/mocks/project-events';
import { failure } from '@/mocks/responses';
import { pdfFixture } from '@/mocks/pdf-fixture';
import { renderApp } from '@/test/render-app';
import { server } from '@/test/server';
import type { Proposal, ProposalSection } from './proposal-queries';

const proposalsUrl = '/api/v1/projects/:pid/vkr/proposals';
const section: ProposalSection = {
  section_id: 'revision.section',
  title: 'Глава',
  kind: 'section',
  heading: { path: 'chapter.tex', start_line: 1, end_line: 1, version: 1 },
  ranges: [],
};
const original = 'Старый текст.\n';
const prompt = 'Уточни формулировку по материалам.';
const makeProposal = (): Proposal => ({
  id: 'preview-id',
  section_id: section.section_id,
  base_revision: 10,
  status: 'queued',
  created_at: timestamp,
  finished_at: null,
  summary: '',
  error: null,
  build: null,
  hunks: [],
});
const hunks: Proposal['hunks'] = [
  {
    id: 'accept',
    path: 'chapter.tex',
    start_line: 1,
    before: original,
    after: 'Новый текст.\n',
    status: 'pending',
    changeset_id: null,
  },
  {
    id: 'reject',
    path: 'unused.tex',
    start_line: null,
    before: null,
    after: 'Новый файл.\n',
    status: 'pending',
    changeset_id: null,
  },
  {
    id: 'stale',
    path: 'stale.tex',
    start_line: 1,
    before: 'База.\n',
    after: 'Изменение.\n',
    status: 'pending',
    changeset_id: null,
  },
];

function mockWorkspace(state: { items: Proposal[]; section: ProposalSection }) {
  const project = mockState.current.projects.get(demoId)!;
  project.project.kind = 'vkr';
  project.project.template_slug = 'mtuci-vkr';
  project.files.set('chapter.tex', newFile('chapter.tex', original));
  server.use(
    http.get('/api/v1/projects/:pid/vkr/outline', () =>
      HttpResponse.json({
        source_revision: 'revision',
        sections: [state.section],
        introduction: { goal: null, tasks: [] },
        incomplete: false,
      }),
    ),
    http.get(proposalsUrl, () => HttpResponse.json({ items: state.items, has_more: false })),
    http.get(proposalsUrl + '/:proposal', ({ params }) =>
      HttpResponse.json(state.items.find((item) => item.id === params.proposal)),
    ),
  );
  renderApp('/projects/' + demoId);
  return project;
}

test('черновой прогон сохраняет правки в редакторе и принимает отдельные фрагменты', async () => {
  const state = { items: [] as Proposal[], section };
  const proposal = makeProposal();
  const project = mockWorkspace(state);
  const post = vi.fn(async ({ request }) => {
    expect(await request.json()).toEqual({ text: prompt, section_id: section.section_id });
    state.items = [proposal];
    return HttpResponse.json(proposal, { status: 202 });
  });
  const put = vi.fn(async ({ request, params }) => {
    const { decision } = await request.json();
    const hunk = proposal.hunks.find((item) => item.id === params.hunk)!;
    hunk.status = decision === 'accept' ? 'accepted' : 'rejected';
    if (decision === 'accept') {
      const file = project.files.get('chapter.tex')!;
      expect(file.text).toContain('Правка студента');
      file.text = file.text.replace(original.trim(), 'Новый текст.');
      file.info.version += 1;
    }
    return HttpResponse.json(hunk);
  });
  server.use(
    http.post(proposalsUrl, post),
    http.put(proposalsUrl + '/:proposal/hunks/:hunk', put),
    http.get(
      proposalsUrl + '/:proposal/preview',
      () => new HttpResponse(pdfFixture, { headers: { 'Content-Type': 'application/pdf' } }),
    ),
  );
  const user = userEvent.setup();
  await user.click(await screen.findByRole('button', { name: 'Глава' }));
  const editor = await screen.findByRole('textbox', { name: 'Редактор chapter.tex' });
  await user.click(screen.getByRole('button', { name: /^Предложения ИИ$/ }));
  const panel = within(screen.getByRole('region', { name: 'Предложения ИИ' }));
  expect(panel.getByRole('combobox', { name: 'Раздел для предложения' })).toHaveValue(
    section.section_id,
  );
  fireEvent.change(panel.getByRole('textbox', { name: 'Что предложить' }), {
    target: { value: prompt },
  });
  await user.click(panel.getByRole('button', { name: 'Запросить предложение' }));
  expect(await panel.findByText('Можно продолжать редактировать записку.')).toBeVisible();
  expect(editor).toHaveAttribute('aria-readonly', 'false');
  const view = EditorView.findFromDOM(editor)!;
  await act(() =>
    view.dispatch({ changes: { from: view.state.doc.length, insert: 'Правка студента.\n' } }),
  );

  await act(async () => {
    proposal.status = 'done';
    proposal.summary = 'Отчёт тестовой модели';
    proposal.build = { status: 'ok', pages: 3, errors: [], has_pdf: true };
    proposal.hunks = hunks.slice(0, 2).map((hunk) => ({ ...hunk }));
    emitMockEvent(demoId, {
      event: 'vkr.proposal.updated',
      data: { proposal_id: proposal.id, status: 'done' },
    });
  });
  expect(await panel.findByText('Отчёт тестовой модели')).toBeVisible();
  expect(await screen.findByRole('button', { name: 'Открыть предложение: Глава' })).toBeVisible();
  await user.click(panel.getByRole('button', { name: 'Открыть черновой PDF' }));
  const dialog = within(screen.getByRole('dialog', { name: 'Черновой PDF' }));
  expect(await dialog.findByText('Содержимое PDF: страница 1')).toBeVisible();
  await user.click(dialog.getByRole('button', { name: 'Закрыть' }));
  const first = within(panel.getByRole('article', { name: 'Фрагмент chapter.tex, строка 1' }));
  const second = within(panel.getByRole('article', { name: 'Фрагмент unused.tex' }));
  await user.click(first.getByRole('button', { name: 'Принять' }));
  expect(await first.findByText('Принят')).toBeVisible();
  expect(second.getByText('Ждёт решения')).toBeVisible();
  await user.click(second.getByRole('button', { name: 'Отклонить' }));
  expect(await second.findByText('Отклонён')).toBeVisible();
  await waitFor(() => expect(view.state.doc.toString()).toBe('Новый текст.\nПравка студента.\n'));
  expect(post).toHaveBeenCalledOnce();
  expect(put).toHaveBeenCalledTimes(2);
});

test('конфликт обновляет фрагмент до устаревшего и предлагает новый запрос', async () => {
  const proposal = { ...makeProposal(), status: 'done' as const, hunks: [{ ...hunks[2]! }] };
  mockWorkspace({ items: [proposal], section });
  server.use(
    http.put(proposalsUrl + '/:proposal/hunks/stale', () => {
      proposal.hunks[0]!.status = 'stale';
      return failure(409, 'proposal_conflict', 'Исходник изменился.');
    }),
  );
  const user = userEvent.setup();
  await user.click(await screen.findByRole('button', { name: 'Открыть предложение: Глава' }));
  const hunk = within(await screen.findByRole('article', { name: 'Фрагмент stale.tex, строка 1' }));
  await user.click(hunk.getByRole('button', { name: 'Принять' }));
  expect(await hunk.findByText('Устарел')).toBeVisible();
  expect(await hunk.findByRole('alert')).toHaveTextContent('Исходник изменился.');
  await user.click(hunk.getByRole('button', { name: 'Запросить заново' }));
  expect(screen.getByRole('textbox', { name: 'Что предложить' })).toHaveFocus();
  expect(screen.getByRole('combobox', { name: 'Раздел для предложения' })).toHaveValue(
    section.section_id,
  );
});
