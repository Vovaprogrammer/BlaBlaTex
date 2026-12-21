import { useId, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Button } from '@/components/ui/button';
import { ErrorState, LoadingState } from '@/components/screen-state';
import {
  changeVkrScan,
  scanSlots,
  useVkrScans,
  vkrError,
  vkrScansKey,
  type ScanAction,
  type ScanSlot,
} from './vkr-queries';

const slots = Object.keys(scanSlots) as ScanSlot[];

export function VkrScans({
  id,
  locked,
  current,
  owner,
}: {
  id: string;
  locked: boolean;
  current: () => boolean;
  owner?: string;
}) {
  const prefix = useId();
  const [confirm, setConfirm] = useState<ScanSlot>();
  const scans = useVkrScans(id);
  const client = useQueryClient();
  const action = useMutation({
    mutationKey: vkrScansKey(id),
    meta: { inlineErrors: true, sessionUserId: owner },
    mutationFn: (command: ScanAction) => {
      if (!current()) throw new DOMException('Сессия изменилась', 'AbortError');
      return changeVkrScan(id, command, current);
    },
    onSuccess: async (_, command) => {
      if (!current() || command.kind === 'download') return;
      setConfirm(undefined);
      await client.invalidateQueries({ queryKey: vkrScansKey(id), exact: true });
    },
  });
  if (!scans.data)
    return scans.isError ? (
      <ErrorState
        error={scans.error}
        retry={() => void scans.refetch()}
        retrying={scans.isFetching}
      />
    ) : (
      <LoadingState>Загружаем сканы…</LoadingState>
    );
  return (
    <div className="space-y-3">
      <p className="text-sm text-muted-foreground">PDF, PNG или JPEG до 20 МБ на каждую позицию.</p>
      {scans.isError && (
        <ErrorState
          error={scans.error}
          retry={() => void scans.refetch()}
          retrying={scans.isFetching}
        />
      )}
      <ul aria-label="Подписанные сканы ВКР" className="grid gap-3 sm:grid-cols-2">
        {slots.map((slot) => {
          const label = scanSlots[slot];
          const scan = scans.data?.find((item) => item.slot === slot);
          const inputId = `${prefix}-${slot}`;
          const busy = action.isPending;
          return (
            <li key={slot} className="min-w-0 space-y-3 rounded-xl border p-3">
              <h3 className="font-medium">{label}</h3>
              <p className={`break-all text-sm ${scan ? '' : 'text-muted-foreground'}`}>
                {scan?.filename ?? 'Скан не загружен'}
              </p>
              <div className="flex flex-wrap gap-2">
                <input
                  type="file"
                  id={inputId}
                  aria-label={`Скан: ${label}`}
                  accept=".pdf,.png,.jpg,.jpeg"
                  className="sr-only peer"
                  disabled={busy || locked}
                  onChange={(event) => {
                    const file = event.currentTarget.files?.[0];
                    event.currentTarget.value = '';
                    if (file) action.mutate({ kind: 'upload', slot, file });
                  }}
                />
                <label
                  htmlFor={inputId}
                  className="inline-flex cursor-pointer items-center rounded-md border px-3 py-1 text-sm hover:bg-accent peer-focus-visible:ring-2 peer-focus-visible:ring-ring peer-disabled:pointer-events-none peer-disabled:opacity-50"
                >
                  {scan ? 'Заменить' : 'Загрузить'}
                </label>
                {scan && (
                  <>
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      aria-label={`Скачать скан: ${label}`}
                      disabled={busy}
                      onClick={() => action.mutate({ kind: 'download', slot })}
                    >
                      Скачать
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="ghost"
                      aria-label={`Удалить скан: ${label}`}
                      disabled={busy || locked}
                      onClick={() => {
                        action.reset();
                        setConfirm(slot);
                      }}
                    >
                      Удалить
                    </Button>
                  </>
                )}
              </div>
              {confirm === slot && scan && (
                <div className="space-y-2 text-sm">
                  <p>Удалить «{scan.filename}»?</p>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={busy}
                      onClick={() => setConfirm(undefined)}
                    >
                      Отмена
                    </Button>
                    <Button
                      type="button"
                      size="sm"
                      variant="destructive"
                      disabled={busy || locked}
                      onClick={() => action.mutate({ kind: 'remove', slot })}
                    >
                      Удалить скан
                    </Button>
                  </div>
                </div>
              )}
              {action.variables?.slot === slot &&
                (busy ? (
                  <p role="status" className="text-sm">
                    Выполняем операцию…
                  </p>
                ) : (
                  action.error && (
                    <p role="alert" className="text-sm text-destructive">
                      {vkrError(action.error)}
                    </p>
                  )
                ))}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
