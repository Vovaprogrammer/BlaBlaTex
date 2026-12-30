import { useId, useState } from 'react';
import { useIsMutating, useMutation, useQueryClient } from '@tanstack/react-query';
import { Dialog } from 'radix-ui';
import { ApiError } from '@/api/api-error';
import type { components } from '@/api/schema';
import { Button } from '@/components/ui/button';
import { ErrorState, LoadingState } from '@/components/screen-state';
import { sessionKey, useSession } from '@/features/auth/use-session';
import { useDraftStore } from '@/features/editor/draft-context';
import { workspaceKeys } from '@/features/workspace/workspace-queries';
import { VkrAssignmentFields, VkrTitleFields } from './vkr-fields';
import { invalidAssignment, mergeVkrData, updateDraft, type Draft, type VkrData } from './vkr-form';
import { saveVkrData, useVkrData, vkrError, vkrKey, vkrScansKey } from './vkr-queries';
import { VkrScans } from './vkr-scans';

const sections = { title: 'Титул', assignment: 'Задание', scans: 'Подписанные сканы' } as const;
type Section = keyof typeof sections;

export function VkrWorkDataDialog({
  id,
  locked,
  onClose,
  returnFocus,
}: {
  id: string;
  locked: boolean;
  onClose: () => void;
  returnFocus: () => void;
}) {
  const data = useVkrData(id);
  const formId = useId();
  const [section, setSection] = useState<Section>('title');
  const [patch, setPatch] = useState<Draft>({});
  const [invalid, setInvalid] = useState<string>();
  const client = useQueryClient();
  const drafts = useDraftStore();
  const { data: session } = useSession();
  const owner = session?.user.id;
  const current = () =>
    owner !== undefined &&
    client.getQueryData<components['schemas']['MeResponse'] | null>(sessionKey)?.user.id === owner;
  const scanPending = useIsMutating({ mutationKey: vkrScansKey(id), exact: true }) > 0;
  const save = useMutation({
    meta: { inlineErrors: true, sessionUserId: owner },
    mutationFn: () => {
      if (!current()) throw new DOMException('Сессия изменилась', 'AbortError');
      return saveVkrData(id, patch);
    },
    onError: (error) => {
      if (current() && error instanceof ApiError && error.code === 'vkr_conflict') {
        void client.invalidateQueries({ queryKey: vkrKey(id), exact: true });
      }
    },
    onSuccess: async (saved) => {
      if (!current()) return;
      await client.cancelQueries({ queryKey: vkrKey(id), exact: true });
      if (!current()) return;
      client.setQueryData(vkrKey(id), saved);
      void drafts.refresh(id, 'meta.tex');
      void client.invalidateQueries({ queryKey: workspaceKeys.tree(id), exact: true });
      onClose();
    },
  });
  const pending = save.isPending || scanPending;
  const value = mergeVkrData(data.data ?? {}, patch);
  const edited = Boolean(patch.title || patch.assignment);
  function change(updated: VkrData) {
    setInvalid(undefined);
    if (save.isError) save.reset();
    setPatch((previous) => updateDraft(previous, updated, data.data ?? {}));
  }
  return (
    <Dialog.Root
      open
      onOpenChange={(open) => {
        if (!open && !pending) onClose();
      }}
    >
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/60" />
        <Dialog.Content
          className="fixed top-1/2 left-1/2 z-50 max-h-[90svh] w-[calc(100%-2rem)] max-w-2xl -translate-x-1/2 -translate-y-1/2 overflow-auto rounded-2xl border bg-card p-5 shadow-xl"
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            returnFocus();
          }}
        >
          <Dialog.Title className="text-xl font-semibold">Данные работы</Dialog.Title>
          <Dialog.Description className="my-3 text-sm text-muted-foreground">
            Титул, черновик задания и подписанные сканы ВКР.
          </Dialog.Description>
          <div role="group" aria-label="Разделы данных ВКР" className="mb-4 flex flex-wrap gap-2">
            {(Object.keys(sections) as Section[]).map((key) => (
              <Button
                key={key}
                type="button"
                size="sm"
                variant={section === key ? 'secondary' : 'outline'}
                aria-pressed={section === key}
                disabled={pending}
                onClick={() => setSection(key)}
              >
                {sections[key]}
              </Button>
            ))}
          </div>
          {locked && (
            <p role="status" className="mb-3 text-sm">
              Изменения доступны после завершения работы помощника.
            </p>
          )}
          {section === 'scans' ? (
            <VkrScans id={id} owner={owner} current={current} locked={locked} />
          ) : data.isError && !data.data ? (
            <ErrorState
              error={data.error}
              retry={() => void data.refetch()}
              retrying={data.isFetching}
            />
          ) : !data.data ? (
            <LoadingState>Загружаем данные ВКР…</LoadingState>
          ) : (
            <form
              id={formId}
              noValidate
              onSubmit={(event) => {
                event.preventDefault();
                if (!edited || locked || pending) return;
                const error = invalidAssignment(patch);
                if (error) {
                  setInvalid(error);
                  setSection('assignment');
                  return;
                }
                save.mutate();
              }}
            >
              <fieldset disabled={locked || pending} aria-label={sections[section]}>
                {section === 'title' ? (
                  <VkrTitleFields value={value.title} change={(title) => change({ title })} />
                ) : (
                  <VkrAssignmentFields
                    value={value.assignment}
                    change={(assignment) => change({ assignment })}
                  />
                )}
              </fieldset>
            </form>
          )}
          {(invalid || save.error) && (
            <p role="alert" className="mt-3 text-sm text-destructive">
              {invalid ?? vkrError(save.error)}
            </p>
          )}
          <div className="mt-4 flex flex-wrap justify-end gap-2">
            <Button type="button" variant="outline" disabled={pending} onClick={onClose}>
              Закрыть
            </Button>
            {section !== 'scans' && data.data && (
              <Button type="submit" form={formId} disabled={!edited || locked || pending}>
                {save.isPending ? 'Сохраняем…' : 'Сохранить изменения'}
              </Button>
            )}
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
