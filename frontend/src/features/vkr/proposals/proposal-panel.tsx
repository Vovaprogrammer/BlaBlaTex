import { lazy, Suspense, useRef, useState } from 'react';
import { Dialog } from 'radix-ui';
import { Button } from '@/components/ui/button';
import { ErrorState, LoadingState } from '@/components/screen-state';
import { initialPdfPosition } from '@/features/pdf/pdf-position';
import { vkrError } from '../vkr-queries';
import {
  currentProposalSection,
  proposalRunning,
  useProposal,
  useProposalActions,
  useProposalPdf,
  type Hunk,
  type Proposal,
  type ProposalInfo,
  type ProposalRequest,
  type ProposalSection,
  type useProposals,
} from './proposal-queries';

const PdfViewer = lazy(() =>
  import('@/features/pdf/pdf-viewer').then((module) => ({ default: module.PdfViewer })),
);

const states: Record<ProposalInfo['status'], string> = {
  queued: 'В очереди',
  running: 'Готовим предложение…',
  done: 'Готово',
  failed: 'Прогон завершился ошибкой',
};
const hunkStates: Record<Hunk['status'], string> = {
  pending: 'Ждёт решения',
  accepted: 'Принят',
  rejected: 'Отклонён',
  stale: 'Устарел',
};
const builds = {
  ok: 'Черновой PDF собран',
  error: 'Ошибка черновой сборки',
  timeout: 'Время черновой сборки истекло',
};
const dateFormat = new Intl.DateTimeFormat('ru', { dateStyle: 'short', timeStyle: 'short' });
const labelClass = 'grid min-w-0 gap-1 text-sm font-medium';
const inputClass =
  'min-h-10 w-full rounded-lg border bg-secondary px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-ring';

export function ProposalPanel({
  id,
  list,
  items,
  sections,
  activeSection,
  selected,
  locked,
  onSelect,
  onCreated,
  savedRequests,
}: {
  id: string;
  list: ReturnType<typeof useProposals>;
  items: ProposalInfo[];
  sections: ProposalSection[];
  activeSection?: ProposalSection;
  selected?: string;
  locked: boolean;
  onSelect: (id: string) => void;
  onCreated: (id: string, request: ProposalRequest) => void;
  savedRequests: Readonly<Record<string, ProposalRequest>>;
}) {
  const resolvedId = selected ?? items[0]?.id;
  const detail = useProposal(id, resolvedId);
  const { submit, decide } = useProposalActions(id);
  const [request, setRequest] = useState('');
  const [scope, setScope] = useState<ProposalSection | null | 'unavailable'>();
  const [preview, setPreview] = useState<string>();
  const requestField = useRef<HTMLTextAreaElement>(null);
  const chosen = scope === undefined ? activeSection : (scope ?? undefined);
  const section =
    chosen && chosen !== 'unavailable' ? currentProposalSection(sections, chosen) : undefined;
  const proposal = detail.data;

  function repeat() {
    if (!proposal) return;
    const previous = savedRequests[proposal.id];
    const target =
      previous?.section ?? sections.find((item) => item.section_id === proposal.section_id);
    setScope(target ?? (proposal.section_id ? 'unavailable' : null));
    setRequest(previous?.text ?? '');
    requestField.current?.focus();
  }

  return (
    <section aria-label="Предложения ИИ" className="flex h-full min-h-0 flex-col">
      <div className="min-h-0 flex-1 space-y-4 overflow-auto p-3 sm:p-4">
        <h2 className="text-lg font-semibold">Предложения ИИ</h2>
        <form
          className="space-y-3 rounded-xl border p-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (locked || submit.isPending || !request.trim() || (chosen && !section)) return;
            const input = { text: request.trim(), section };
            submit.mutate(input, {
              onSuccess: (created) => {
                setRequest('');
                onCreated(created.id, input);
              },
            });
          }}
        >
          <label className={labelClass}>
            <span>Раздел для предложения</span>
            <select
              className={inputClass}
              value={section?.section_id ?? (chosen ? 'unavailable' : '')}
              disabled={submit.isPending}
              onChange={(event) =>
                setScope(sections.find((item) => item.section_id === event.target.value) ?? null)
              }
            >
              <option value="">Вся записка</option>
              {chosen && !section && (
                <option value="unavailable" disabled>
                  Раздел изменился
                </option>
              )}
              {sections.map((item) => (
                <option key={item.section_id} value={item.section_id}>
                  {item.title}
                </option>
              ))}
            </select>
          </label>
          <label className={labelClass}>
            <span>Что предложить</span>
            <textarea
              ref={requestField}
              className={inputClass}
              rows={3}
              maxLength={4000}
              required
              value={request}
              disabled={submit.isPending}
              onChange={(event) => setRequest(event.target.value)}
            />
          </label>
          <Button
            type="submit"
            disabled={locked || submit.isPending || !request.trim() || Boolean(chosen && !section)}
          >
            {submit.isPending ? 'Отправляем запрос…' : 'Запросить предложение'}
          </Button>
          {submit.error && (
            <p role="alert" className="text-sm text-destructive">
              {vkrError(submit.error)}
            </p>
          )}
        </form>

        {list.isPending && <LoadingState>Загружаем предложения…</LoadingState>}
        {list.isError && (
          <ErrorState
            error={list.error}
            retry={() => void list.refetch()}
            retrying={list.isFetching}
          />
        )}
        {items.length > 0 && (
          <label className={labelClass}>
            <span>Предложения проекта</span>
            <select
              className={inputClass}
              value={resolvedId}
              onChange={(event) => onSelect(event.target.value)}
            >
              {resolvedId && !items.some((item) => item.id === resolvedId) && (
                <option value={resolvedId}>Новое предложение</option>
              )}
              {items.map((item) => (
                <option key={item.id} value={item.id}>
                  {dateFormat.format(new Date(item.created_at))} ·{' '}
                  {sections.find((section) => section.section_id === item.section_id)?.title ??
                    (item.section_id ? 'Раздел ВКР' : 'Вся записка')}{' '}
                  · {states[item.status]}
                </option>
              ))}
            </select>
          </label>
        )}
        {list.hasNextPage && (
          <Button
            size="sm"
            variant="outline"
            disabled={list.isFetchingNextPage}
            onClick={() => void list.fetchNextPage()}
          >
            Загрузить ещё
          </Button>
        )}
        {resolvedId && detail.isPending && <LoadingState>Открываем отчёт…</LoadingState>}
        {detail.isError && (
          <ErrorState
            error={detail.error}
            retry={() => void detail.refetch()}
            retrying={detail.isFetching}
          />
        )}
        {proposal && (
          <>
            <ProposalReport
              proposal={proposal}
              onPreview={() => setPreview(proposal.id)}
              onRepeat={repeat}
            />
            {proposal.hunks.map((hunk) => (
              <article
                key={hunk.id}
                className="space-y-2 rounded-xl border p-3"
                aria-label={
                  'Фрагмент ' + hunk.path + (hunk.start_line ? ', строка ' + hunk.start_line : '')
                }
              >
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <h3 className="min-w-0 text-sm font-semibold [overflow-wrap:anywhere]">
                    {hunk.path}
                    {hunk.start_line ? ' · строка ' + hunk.start_line : ''}
                  </h3>
                  <span className="text-xs text-muted-foreground">{hunkStates[hunk.status]}</span>
                </div>
                <details
                  className="rounded-lg border p-2"
                  open={hunk.status === 'pending' || undefined}
                >
                  <summary className="cursor-pointer text-sm font-medium">
                    Сравнение фрагмента
                  </summary>
                  <div className="mt-2 grid gap-2">
                    <DiffPart title="Было" text={hunk.before} empty="Новый файл" />
                    <DiffPart title="Предложено" text={hunk.after} empty="Удаление файла" added />
                  </div>
                </details>
                {hunk.status === 'pending' && (
                  <div className="flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      disabled={locked || decide.isPending}
                      onClick={() =>
                        decide.mutate({ proposalId: proposal.id, hunk, decision: 'accept' })
                      }
                    >
                      Принять
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={decide.isPending}
                      onClick={() =>
                        decide.mutate({ proposalId: proposal.id, hunk, decision: 'reject' })
                      }
                    >
                      Отклонить
                    </Button>
                  </div>
                )}
                {hunk.status === 'stale' && (
                  <Button size="sm" variant="outline" onClick={repeat}>
                    Запросить заново
                  </Button>
                )}
                {decide.error &&
                  decide.variables?.proposalId === proposal.id &&
                  decide.variables.hunk.id === hunk.id && (
                    <p role="alert" className="text-sm text-destructive">
                      {vkrError(decide.error)}
                    </p>
                  )}
              </article>
            ))}
          </>
        )}
      </div>
      {preview && (
        <ProposalPdf
          key={preview}
          pid={id}
          proposalId={preview}
          close={() => setPreview(undefined)}
        />
      )}
    </section>
  );
}

function DiffPart({
  title,
  text,
  empty,
  added = false,
}: {
  title: string;
  text: string | null;
  empty: string;
  added?: boolean;
}) {
  return (
    <div
      className={
        added
          ? 'min-w-0 rounded-lg border border-emerald-500/30 bg-emerald-500/5 p-2'
          : 'min-w-0 rounded-lg border border-destructive/30 bg-destructive/5 p-2'
      }
    >
      <p className="mb-1 text-xs font-medium text-muted-foreground">{title}</p>
      {text === null ? (
        <p className="text-sm">{empty}</p>
      ) : (
        <pre className="max-h-60 overflow-auto whitespace-pre-wrap break-words text-xs">{text}</pre>
      )}
    </div>
  );
}

function ProposalReport({
  proposal,
  onPreview,
  onRepeat,
}: {
  proposal: Proposal;
  onPreview: () => void;
  onRepeat: () => void;
}) {
  const build = proposal.build;
  return (
    <article aria-label="Отчёт по предложению" className="space-y-2 rounded-xl border p-3">
      <h3 className="font-semibold">Отчёт по предложению</h3>
      <p role="status" className="text-sm">
        {states[proposal.status]}
      </p>
      {proposalRunning(proposal.status) && (
        <p className="text-sm text-muted-foreground">Можно продолжать редактировать записку.</p>
      )}
      {proposal.summary && (
        <p className="text-sm whitespace-pre-wrap break-words">{proposal.summary}</p>
      )}
      {proposal.error && (
        <p role="alert" className="text-sm text-destructive">
          {proposal.error}
        </p>
      )}
      {build && (
        <div className="space-y-2 border-t pt-2">
          <p className="text-sm font-medium">
            {builds[build.status]}
            {build.pages ? ' · страниц: ' + build.pages : ''}
          </p>
          {!!build.errors.length && (
            <ul className="list-disc space-y-1 pl-4 text-sm">
              {build.errors.map((error, index) => (
                <li key={index} className="break-words">
                  {[error.file, error.line].filter(Boolean).join(':')}
                  {error.file || error.line ? ' — ' : ''}
                  {error.message}
                </li>
              ))}
            </ul>
          )}
          {build.has_pdf && (
            <Button size="sm" variant="outline" onClick={onPreview}>
              Открыть черновой PDF
            </Button>
          )}
        </div>
      )}
      {proposal.status === 'done' && !proposal.hunks.length && (
        <p className="text-sm text-muted-foreground">Изменений в файлах нет.</p>
      )}
      {proposal.status === 'failed' && (
        <Button size="sm" variant="outline" onClick={onRepeat}>
          Запросить заново
        </Button>
      )}
    </article>
  );
}

function ProposalPdf({
  pid,
  proposalId,
  close,
}: {
  pid: string;
  proposalId: string;
  close: () => void;
}) {
  const pdf = useProposalPdf(pid, proposalId);
  const [position] = useState(initialPdfPosition);
  return (
    <Dialog.Root
      open
      onOpenChange={(open) => {
        if (!open) close();
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/60" />
        <Dialog.Content className="fixed top-1/2 left-1/2 z-50 flex h-[88svh] w-[calc(100%-1rem)] max-w-4xl -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-xl border bg-card">
          <div className="flex items-center justify-between gap-2 border-b p-3">
            <Dialog.Title className="font-semibold">Черновой PDF</Dialog.Title>
            <Dialog.Close asChild>
              <Button size="sm" variant="outline">
                Закрыть
              </Button>
            </Dialog.Close>
          </div>
          <Dialog.Description className="sr-only">
            Предпросмотр отдельной черновой сборки предложения.
          </Dialog.Description>
          {pdf.isPending && <LoadingState className="p-3">Загружаем черновой PDF…</LoadingState>}
          {pdf.isError && (
            <ErrorState
              className="m-3"
              error={pdf.error}
              retry={() => void pdf.refetch()}
              retrying={pdf.isFetching}
            />
          )}
          {pdf.data && (
            <div className="min-h-0 flex-1">
              <Suspense
                fallback={<LoadingState className="p-3">Открываем просмотрщик…</LoadingState>}
              >
                <PdfViewer blob={pdf.data} position={position} />
              </Suspense>
            </div>
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
