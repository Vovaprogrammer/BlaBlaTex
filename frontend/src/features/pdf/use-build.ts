import { useEffect } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/api/client';
import { ApiError } from '@/api/api-error';
import type { components } from '@/api/schema';
import { useDraftStore } from '@/features/editor/draft-context';
import { sessionKey, useSession } from '@/features/auth/use-session';
import { buildKeys, useLatestBuild, type BuildDocument } from './pdf-queries';

type Build = components['schemas']['BuildOut'];
export const isBuilding = (build?: Build | null) =>
  build?.status === 'queued' || build?.status === 'running';
export function useBuild(id: string, document: BuildDocument = 'main') {
  const client = useQueryClient();
  const drafts = useDraftStore();
  const { data: session } = useSession();
  const latest = useLatestBuild(id, undefined, document);
  const successful = useLatestBuild(id, 'ok', document);
  const currentId = latest.data?.id;
  const current = useQuery({
    queryKey: buildKeys.build(currentId ?? ''),
    enabled: Boolean(currentId),
    initialData: latest.data?.id === currentId ? (latest.data ?? undefined) : undefined,
    staleTime: 0,
    queryFn: async ({ signal }) => {
      const { data } = await api.GET('/api/v1/builds/{bid}', {
        params: { path: { bid: currentId! } },
        signal,
      });
      if (!data)
        throw new ApiError(0, 'invalid_response', 'Не удалось прочитать состояние сборки.');
      return data;
    },
    refetchInterval: (query) => (isBuilding(query.state.data) ? 1000 : false),
  });
  const active = current.data ?? latest.data;
  const activePdf = active?.status === 'ok' && active.has_pdf ? active : null;
  const previousPdf = successful.data?.has_pdf ? successful.data : null;
  const shownPdf =
    activePdf &&
    (!previousPdf || Date.parse(activePdf.created_at) >= Date.parse(previousPdf.created_at))
      ? activePdf
      : previousPdf;
  useEffect(() => {
    if (!activePdf || !session?.user.id) return;
    // Запоздавший GET успешной сборки не должен затереть новый результат из опроса.
    const queryKey = buildKeys.successful(id, document);
    void client.cancelQueries({ queryKey, exact: true }).then(() => {
      if (
        client.getQueryData<components['schemas']['MeResponse'] | null>(sessionKey)?.user.id !==
        session?.user.id
      )
        return;
      client.setQueryData<Build | null>(queryKey, (previous) =>
        previous && Date.parse(previous.created_at) > Date.parse(activePdf.created_at)
          ? previous
          : activePdf,
      );
    });
  }, [activePdf, client, document, id, session?.user.id]);
  const start = useMutation({
    meta: { sessionUserId: session?.user.id },
    mutationFn: async (target: BuildDocument) => {
      await drafts.flush(id);
      await client.cancelQueries({ queryKey: buildKeys.latest(id, target), exact: true });
      if (
        client.getQueryData<components['schemas']['MeResponse'] | null>(sessionKey)?.user.id !==
        session?.user.id
      )
        throw new ApiError(0, 'session_changed', 'Сессия изменилась. Войдите заново.');
      const { data } = await api.POST('/api/v1/projects/{pid}/builds', {
        params: { path: { pid: id }, query: { document: target === 'main' ? undefined : target } },
      });
      if (!data) throw new ApiError(0, 'invalid_response', 'Сервер не подтвердил запуск сборки.');
      return data;
    },
    onSuccess: async (data, target) => {
      const queryKey = buildKeys.latest(id, target);
      await client.cancelQueries({ queryKey, exact: true });
      if (
        client.getQueryData<components['schemas']['MeResponse'] | null>(sessionKey)?.user.id !==
        session?.user.id
      )
        return;
      client.setQueryData(buildKeys.build(data.id), data);
      client.setQueryData<Build>(queryKey, (previous) =>
        previous && Date.parse(previous.created_at) > Date.parse(data.created_at) ? previous : data,
      );
    },
  });
  return {
    latest,
    successful,
    current,
    active,
    shownPdf,
    start: {
      run: () => start.mutate(document),
      isPending: start.isPending,
      error: start.variables === document ? start.error : null,
    },
    busy: start.isPending || isBuilding(active),
  };
}
export type BuildController = ReturnType<typeof useBuild>;
