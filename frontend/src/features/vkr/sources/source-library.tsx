import { useState } from 'react';
import { Dialog } from 'radix-ui';
import { Button } from '@/components/ui/button';
import { ErrorState, LoadingState } from '@/components/screen-state';
import type { MaterialUpload } from '@/features/materials/use-material-upload';
import type { ProjectFile } from '@/features/workspace/file-tree-data';
import { vkrError } from '../vkr-queries';
import { CatalogForm, LookupForm, RecordForm, SourceSummary } from './source-forms';
import { useChangeSource, useVkrSources, type Source, type SourceChange } from './source-queries';

type Action = { kind: 'new' } | { kind: 'edit' | 'delete'; source: Source };
const modes = [
  ['catalog', 'Каталоги'],
  ['manual', 'Вручную'],
  ['website', 'С сайта'],
  ['pdf', 'Из PDF'],
] as const;

export function SourceLibrary({
  pid,
  files,
  locked,
  upload,
}: {
  pid: string;
  files: ProjectFile[];
  locked: boolean;
  upload: MaterialUpload;
}) {
  const sources = useVkrSources(pid);
  const mutation = useChangeSource(pid);
  const [dialog, setDialog] = useState<Action>();
  const [mode, setMode] = useState<(typeof modes)[number][0]>('catalog');
  const pdfs = files.filter((file) => file.role === 'material' && file.mime === 'application/pdf');
  const blocked = mutation.isPending || locked;
  function show(action: Action) {
    mutation.reset();
    setMode('catalog');
    setDialog(action);
  }
  function save(change: SourceChange) {
    if (!blocked) mutation.mutate(change, { onSuccess: () => setDialog(undefined) });
  }
  return (
    <section
      aria-label="Библиотека источников"
      className="min-h-0 flex-1 space-y-3 overflow-auto p-3"
    >
      <Button size="sm" onClick={() => show({ kind: 'new' })} disabled={locked}>
        Добавить источник
      </Button>
      {sources.isPending && <LoadingState>Загружаем источники…</LoadingState>}
      {sources.isError && (
        <ErrorState
          error={sources.error}
          retry={() => void sources.refetch()}
          retrying={sources.isFetching}
        />
      )}
      {sources.data?.length === 0 && (
        <p className="text-sm text-muted-foreground">В библиотеке пока нет источников.</p>
      )}
      <ul className="space-y-2">
        {sources.data?.map((source) => (
          <li key={source.id} className="space-y-2 rounded-lg border p-2 text-sm">
            <SourceSummary source={source} />
            <div className="flex flex-wrap gap-1">
              <Button
                size="sm"
                variant="ghost"
                onClick={() => show({ kind: 'edit', source })}
                disabled={locked}
                aria-label={'Изменить: ' + source.record.title}
              >
                Изменить
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => show({ kind: 'delete', source })}
                disabled={locked}
                aria-label={'Удалить: ' + source.record.title}
              >
                Удалить
              </Button>
            </div>
          </li>
        ))}
      </ul>
      <Dialog.Root
        open={Boolean(dialog)}
        onOpenChange={(open) => {
          if (!open && !mutation.isPending && !upload.isPending) setDialog(undefined);
        }}
      >
        <Dialog.Portal>
          <Dialog.Overlay className="fixed inset-0 z-40 bg-black/60" />
          <Dialog.Content
            className="fixed top-1/2 left-1/2 z-50 max-h-[90svh] w-[calc(100%-2rem)] max-w-xl -translate-x-1/2 -translate-y-1/2 space-y-4 overflow-auto rounded-2xl border bg-card p-5 shadow-xl"
            aria-describedby={undefined}
          >
            <Dialog.Title className="text-xl font-semibold">
              {dialog?.kind === 'edit'
                ? 'Карточка источника'
                : dialog?.kind === 'delete'
                  ? 'Удалить источник'
                  : 'Добавить источник'}
            </Dialog.Title>
            {dialog?.kind === 'new' && (
              <>
                <div role="group" aria-label="Способ добавления" className="flex flex-wrap gap-1">
                  {modes.map(([key, title]) => (
                    <Button
                      key={key}
                      type="button"
                      size="sm"
                      variant={mode === key ? 'secondary' : 'ghost'}
                      aria-pressed={mode === key}
                      disabled={blocked || upload.isPending}
                      onClick={() => {
                        setMode(key);
                        mutation.reset();
                      }}
                    >
                      {title}
                    </Button>
                  ))}
                </div>
                {mode === 'catalog' && <CatalogForm pid={pid} onSave={save} busy={blocked} />}
                {mode === 'manual' && <RecordForm files={pdfs} onSave={save} busy={blocked} />}
                {(mode === 'website' || mode === 'pdf') && (
                  <LookupForm
                    key={mode}
                    pid={pid}
                    method={mode}
                    files={pdfs}
                    upload={upload}
                    onSave={save}
                    busy={blocked}
                  />
                )}
              </>
            )}
            {dialog?.kind === 'edit' && (
              <RecordForm source={dialog.source} files={pdfs} onSave={save} busy={blocked} />
            )}
            {dialog?.kind === 'delete' && (
              <div className="space-y-3">
                <p className="text-sm">
                  Удалить «{dialog.source.record.title}»? Вставленные ссылки останутся в тексте.
                </p>
                <Button
                  type="button"
                  variant="destructive"
                  disabled={blocked}
                  onClick={() => save({ kind: 'delete', id: dialog.source.id })}
                >
                  Подтвердить удаление
                </Button>
              </div>
            )}
            {mutation.error && (
              <p role="alert" className="text-sm text-destructive">
                {vkrError(mutation.error)}
              </p>
            )}
            {locked && (
              <p role="status" className="text-sm">
                Проект временно доступен только для чтения.
              </p>
            )}
            <Dialog.Close asChild>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                disabled={mutation.isPending || upload.isPending}
              >
                Закрыть
              </Button>
            </Dialog.Close>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </section>
  );
}
