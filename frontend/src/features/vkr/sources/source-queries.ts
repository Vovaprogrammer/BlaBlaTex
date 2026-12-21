import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/api/client';
import { ApiError } from '@/api/api-error';
import type { components, paths } from '@/api/schema';
import { sessionKey, useSession } from '@/features/auth/use-session';
import { workspaceKeys } from '@/features/workspace/workspace-queries';

type Schemas = components['schemas'];
export type Source = Schemas['VkrSourceOut'];
export type SourceRecord = Schemas['VkrSourceRecord'];
export type Candidate = Schemas['VkrSourceCandidate'];
const base = '/api/v1/projects/{pid}/vkr/sources';
const item = '/api/v1/projects/{pid}/vkr/sources/{source_id}';
const catalog = '/api/v1/projects/{pid}/vkr/sources/catalog';
type CatalogQuery = NonNullable<paths[typeof catalog]['get']['parameters']['query']>;
export type Lookup =
  paths['/api/v1/projects/{pid}/vkr/sources/resolve']['post']['requestBody']['content']['application/json'];
export const sourcesKey = (id: string) => ['projects', id, 'vkr', 'sources'] as const;

function requireData<T>(data: T | undefined): T {
  if (!data)
    throw new ApiError(0, 'invalid_response', 'Сервер не подтвердил операцию с источниками.');
  return data;
}

export function useVkrSources(pid: string, enabled = true) {
  return useQuery({
    queryKey: sourcesKey(pid),
    enabled,
    queryFn: async ({ signal }) =>
      requireData((await api.GET(base, { params: { path: { pid } }, signal })).data).items,
  });
}

export function useSourceCatalog(pid: string, query?: CatalogQuery) {
  return useQuery({
    queryKey: [...sourcesKey(pid), 'catalog', query],
    enabled: Boolean(query),
    queryFn: async ({ signal }) =>
      requireData(
        (await api.GET(catalog, { params: { path: { pid }, query: query! }, signal })).data,
      ),
  });
}

export function useResolveSource(pid: string) {
  return useMutation({
    meta: { inlineErrors: true },
    mutationFn: async (body: Lookup) =>
      requireData(
        (
          await api.POST('/api/v1/projects/{pid}/vkr/sources/resolve', {
            params: { path: { pid } },
            body,
          })
        ).data,
      ),
  });
}

export type SourceChange =
  | { kind: 'add'; body: Schemas['VkrSourceCreate'] }
  | { kind: 'update'; id: string; body: Schemas['VkrSourcePatch'] }
  | { kind: 'delete'; id: string };

export function useChangeSource(pid: string) {
  const client = useQueryClient();
  const { data: session } = useSession();
  const params = { path: { pid } };
  return useMutation({
    meta: { inlineErrors: true, sessionUserId: session?.user.id },
    mutationFn: async (change: SourceChange) => {
      if (change.kind === 'add')
        return requireData((await api.POST(base, { params, body: change.body })).data);
      const path = { pid, source_id: change.id };
      if (change.kind === 'update')
        return requireData((await api.PATCH(item, { params: { path }, body: change.body })).data);
      await api.DELETE(item, { params: { path } });
      return null;
    },
    onSuccess: async () => {
      if (
        client.getQueryData<Schemas['MeResponse'] | null>(sessionKey)?.user.id !== session?.user.id
      )
        return;
      await Promise.all([
        client.invalidateQueries({ queryKey: sourcesKey(pid), exact: true }),
        client.invalidateQueries({ queryKey: workspaceKeys.tree(pid), exact: true }),
      ]);
    },
  });
}
