import { useRef, useState, type ReactNode } from 'react';
import { Dialog } from 'radix-ui';
import { errorMessage } from '@/app/query-client';
import { Button } from '@/components/ui/button';
import { useTemplateDetail } from '@/features/projects/project-queries';
import { useProjectTree } from '@/features/workspace/workspace-queries';
import type { Run } from './chat-data';
import { quickActions, type QuickAction } from './quick-actions';
import type { ChatActions } from './use-chat-actions';

export function ChatQuickActions({
  project,
  templateSlug,
  actions,
  active,
  unavailable,
  children,
}: {
  project: string;
  templateSlug: string;
  actions: ChatActions;
  active: Run | null;
  unavailable: boolean;
  children: ReactNode;
}) {
  const [selected, setSelected] = useState<QuickAction>();
  const trigger = useRef<HTMLButtonElement>(null);
  const pending = actions.send.isPending;
  const disabled = unavailable || Boolean(active) || pending || actions.uploading;

  return (
    <>
      <div
        role="group"
        aria-label="Быстрые действия"
        className="mx-3 mb-2 flex shrink-0 flex-wrap gap-1.5 lg:mx-5"
      >
        {children}
        {quickActions.map((action) => (
          <Button
            key={action.label}
            type="button"
            variant="outline"
            size="sm"
            disabled={disabled || (action.section && !templateSlug)}
            aria-haspopup={action.section ? 'dialog' : undefined}
            onClick={(event) => {
              if (action.section) {
                trigger.current = event.currentTarget;
                setSelected(action);
              } else {
                void actions.sendQuickAction(action.prompt, active);
              }
            }}
          >
            {action.label}
          </Button>
        ))}
      </div>
      {selected && (
        <QuickActionDialog
          action={selected}
          project={project}
          templateSlug={templateSlug}
          disabled={disabled}
          pending={pending}
          sendError={actions.send.error}
          close={() => setSelected(undefined)}
          restoreFocus={() => trigger.current?.focus()}
          send={(text) => actions.sendQuickAction(text, active)}
        />
      )}
    </>
  );
}

function QuickActionDialog({
  action,
  project,
  templateSlug,
  disabled,
  pending,
  sendError,
  close,
  restoreFocus,
  send,
}: {
  action: QuickAction;
  project: string;
  templateSlug: string;
  disabled: boolean;
  pending: boolean;
  sendError: unknown;
  close: () => void;
  restoreFocus: () => void;
  send: (text: string) => Promise<boolean>;
}) {
  const [sectionId, setSectionId] = useState('');
  const [path, setPath] = useState('');
  const [submitted, setSubmitted] = useState(false);
  const template = useTemplateDetail(templateSlug);
  const tree = useProjectTree(project);
  const sections = template.data?.sections ?? [];
  const imagesOnly = action.material === 'image';
  const files =
    tree.data?.items.filter(
      (file) =>
        file.kind !== 'folder' &&
        file.role === 'material' &&
        (!imagesOnly || file.mime?.startsWith('image/')),
    ) ?? [];
  const section = sections.find(({ id }) => id === sectionId);
  const file = files.find((item) => item.path === path);
  const dataError = template.error ?? (action.material ? tree.error : null);
  const ready = section && (!action.material || file) && !dataError;
  const selectClass = 'h-9 w-full min-w-0 rounded-md border bg-background px-2 text-sm';
  return (
    <Dialog.Root open onOpenChange={(open) => !open && !pending && close()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/60" />
        <Dialog.Content
          className="fixed top-1/2 left-1/2 z-50 max-h-[90dvh] w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 overflow-auto rounded-2xl border bg-card p-5 shadow-xl"
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            restoreFocus();
          }}
        >
          <Dialog.Title className="text-xl font-semibold">{action.label}</Dialog.Title>
          <Dialog.Description className="mt-1 text-sm text-muted-foreground">
            {action.material ? 'Выберите раздел и файл проекта.' : 'Выберите раздел отчёта.'}
          </Dialog.Description>
          <form
            className="mt-4 space-y-3"
            onSubmit={async (event) => {
              event.preventDefault();
              if (disabled || !ready) return;
              const text = action.prompt.replace(/\{(раздел|материал|изображение)\}/g, (_, key) =>
                key === 'раздел' ? `${section.title} (${section.file})` : (file?.path ?? ''),
              );
              setSubmitted(true);
              if (await send(text)) close();
            }}
          >
            <label className="block space-y-1 text-sm font-medium">
              <span>Раздел</span>
              <select
                className={selectClass}
                value={section?.id ?? ''}
                disabled={pending || !sections.length}
                onChange={(event) => setSectionId(event.currentTarget.value)}
              >
                <option value="" disabled>
                  {template.isPending
                    ? 'Загружаем разделы…'
                    : sections.length
                      ? 'Выберите раздел'
                      : 'Нет доступных разделов'}
                </option>
                {sections.map(({ id, title }) => (
                  <option key={id} value={id}>
                    {title}
                  </option>
                ))}
              </select>
            </label>
            {action.material && (
              <label className="block space-y-1 text-sm font-medium">
                <span>{imagesOnly ? 'Изображение' : 'Материал'}</span>
                <select
                  className={selectClass}
                  value={file?.path ?? ''}
                  disabled={pending || !files.length}
                  onChange={(event) => setPath(event.currentTarget.value)}
                >
                  <option value="" disabled>
                    {tree.isPending
                      ? 'Загружаем файлы…'
                      : files.length
                        ? 'Выберите файл'
                        : imagesOnly
                          ? 'Нет изображений в материалах'
                          : 'Нет загруженных материалов'}
                  </option>
                  {files.map(({ path }) => (
                    <option key={path} value={path}>
                      {path}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {dataError && (
              <div className="space-y-2">
                <p role="alert" className="text-sm text-destructive">
                  {errorMessage(dataError)}
                </p>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={() => {
                    if (template.isError) void template.refetch();
                    if (action.material && tree.isError) void tree.refetch();
                  }}
                >
                  Повторить загрузку
                </Button>
              </div>
            )}
            {submitted && sendError != null && (
              <p role="alert" className="text-sm text-destructive">
                {errorMessage(sendError)}
              </p>
            )}
            <div className="flex justify-end gap-2">
              <Dialog.Close asChild>
                <Button type="button" variant="outline" disabled={pending}>
                  Отмена
                </Button>
              </Dialog.Close>
              <Button type="submit" disabled={disabled || !ready}>
                Отправить запрос
              </Button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
