import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Dialog } from 'radix-ui';
import { api } from '@/api/client';
import { ApiError } from '@/api/api-error';
import type { components } from '@/api/schema';
import { Button } from '@/components/ui/button';
import { sessionKey, useSession } from '@/features/auth/use-session';
import { useDraftStore } from '@/features/editor/draft-context';
import type { OpenFileAtLine } from '@/features/editor/editor-navigation';
import { workspaceKeys } from '@/features/workspace/workspace-queries';
import { downloadBlob, downloadFilename } from '@/lib/download';
import { defensePaths, vkrError } from './vkr-queries';

type FileInfo = components['schemas']['FileInfo'];

export function VkrDefense({
  id,
  files,
  locked,
  openFile,
  onCreated,
}: {
  id: string;
  files: FileInfo[];
  locked: boolean;
  openFile: OpenFileAtLine;
  onCreated: () => void;
}) {
  const [dialogOpen, setDialogOpen] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const client = useQueryClient();
  const { data: session } = useSession();
  const drafts = useDraftStore();
  const current = (owner: string) =>
    client.getQueryData<components['schemas']['MeResponse'] | null>(sessionKey)?.user.id === owner;
  const paths = new Set(files.filter((file) => file.kind === 'text').map((file) => file.path));
  const complete = Object.values(defensePaths).every((path) => paths.has(path));
  const needsSlideContent = !paths.has(defensePaths.slide_content);
  const figures = files.filter(
    (file) =>
      needsSlideContent &&
      file.kind === 'binary' &&
      (file.mime === 'image/png' ||
        file.mime === 'image/jpeg' ||
        (file.mime === 'application/pdf' && file.role === 'source')),
  );
  const figurePaths = selected.filter((path) => figures.some((file) => file.path === path));
  const create = useMutation({
    meta: { sessionUserId: session?.user.id, inlineErrors: true },
    mutationFn: async ({ owner, figurePaths }: { owner: string; figurePaths: string[] }) => {
      await drafts.flush(id);
      if (!current(owner)) throw new DOMException('Сессия изменилась', 'AbortError');
      const { data } = await api.POST('/api/v1/projects/{pid}/vkr/defense', {
        params: { path: { pid: id } },
        body: { figure_paths: figurePaths },
      });
      if (!data) throw new ApiError(0, 'invalid_response', 'Сервер не подтвердил создание файлов.');
      if (current(owner)) await client.invalidateQueries({ queryKey: workspaceKeys.tree(id) });
      return data;
    },
    onSuccess(_data, { owner }) {
      if (!current(owner)) return;
      setDialogOpen(false);
      onCreated();
    },
  });
  const download = useMutation({
    meta: { sessionUserId: session?.user.id },
    mutationFn: async (owner: string) => {
      await drafts.flush(id, defensePaths.speech);
      if (!current(owner)) throw new DOMException('Сессия изменилась', 'AbortError');
      const { data, response } = await api.GET('/api/v1/projects/{pid}/vkr/defense/speech', {
        params: { path: { pid: id } },
        parseAs: 'blob',
        cache: 'no-store',
      });
      if (!data) throw new ApiError(0, 'invalid_response', 'Сервер не прислал доклад.');
      if (current(owner))
        downloadBlob(
          data,
          downloadFilename(response.headers.get('Content-Disposition'), 'speech.md'),
        );
    },
  });
  return (
    <div role="group" aria-label="Материалы к защите" className="flex flex-wrap gap-1">
      {!complete && (
        <Dialog.Root
          open={dialogOpen}
          onOpenChange={(open) => {
            if (create.isPending) return;
            if (open) {
              create.reset();
              setSelected([]);
            }
            setDialogOpen(open);
          }}
        >
          <Dialog.Trigger asChild>
            <Button size="sm" variant="outline" disabled={locked || !session}>
              {paths.has(defensePaths.slides) ? 'Восстановить материалы' : 'Сделать презентацию'}
            </Button>
          </Dialog.Trigger>
          <Dialog.Portal>
            <Dialog.Overlay className="fixed inset-0 z-40 bg-black/60" />
            <Dialog.Content className="fixed top-1/2 left-1/2 z-50 max-h-[90svh] w-[calc(100%-2rem)] max-w-lg -translate-x-1/2 -translate-y-1/2 overflow-auto rounded-2xl border bg-card p-6 shadow-xl">
              <Dialog.Title className="text-xl font-semibold">Материалы к защите</Dialog.Title>
              <Dialog.Description className="mt-2 text-sm text-muted-foreground">
                Сервис создаст недостающие файлы для презентации, раздатки и доклада по главам ВКР.
              </Dialog.Description>
              <form
                className="mt-4 space-y-4"
                onSubmit={(event) => {
                  event.preventDefault();
                  if (session && !locked && !create.isPending)
                    create.mutate({ owner: session.user.id, figurePaths });
                }}
              >
                {figures.length > 0 && (
                  <fieldset disabled={create.isPending} className="min-w-0">
                    <legend className="mb-2 text-sm font-medium">Рисунки для слайдов</legend>
                    <div className="max-h-52 space-y-2 overflow-auto rounded-lg border p-3">
                      {figures.map((file) => (
                        <label key={file.path} className="flex items-start gap-2 text-sm">
                          <input
                            type="checkbox"
                            className="mt-0.5 size-4 shrink-0 accent-ring"
                            checked={figurePaths.includes(file.path)}
                            disabled={figurePaths.length >= 50 && !figurePaths.includes(file.path)}
                            onChange={(event) =>
                              setSelected(
                                event.target.checked
                                  ? [...figurePaths, file.path]
                                  : figurePaths.filter((path) => path !== file.path),
                              )
                            }
                          />
                          <span className="break-all">{file.path}</span>
                        </label>
                      ))}
                    </div>
                  </fieldset>
                )}
                {create.error && (
                  <p role="alert" className="text-sm text-destructive">
                    {vkrError(create.error)}
                  </p>
                )}
                <div className="flex flex-wrap justify-end gap-2">
                  <Dialog.Close asChild>
                    <Button type="button" variant="outline" disabled={create.isPending}>
                      Отмена
                    </Button>
                  </Dialog.Close>
                  <Button type="submit" disabled={create.isPending || locked}>
                    {create.isPending ? 'Создаём…' : 'Создать каркас'}
                  </Button>
                </div>
              </form>
            </Dialog.Content>
          </Dialog.Portal>
        </Dialog.Root>
      )}
      {paths.has(defensePaths.slide_content) && (
        <Button size="sm" variant="outline" onClick={() => openFile(defensePaths.slide_content)}>
          Текст слайдов
        </Button>
      )}
      {paths.has(defensePaths.speech) && (
        <>
          <Button size="sm" variant="outline" onClick={() => openFile(defensePaths.speech)}>
            Доклад
          </Button>
          <Button
            size="sm"
            variant="outline"
            disabled={download.isPending || !session}
            onClick={() => {
              if (session) download.mutate(session.user.id);
            }}
          >
            Скачать доклад
          </Button>
        </>
      )}
    </div>
  );
}
