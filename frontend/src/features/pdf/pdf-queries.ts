import { useQuery } from '@tanstack/react-query';
import { api } from '@/api/client';
import { ApiError } from '@/api/api-error';
import { downloadFilename } from '@/lib/download';
import type { components } from '@/api/schema';

export type BuildDocument = components['schemas']['BuildOut']['document'];
const documentKey = (document: BuildDocument) => (document === 'main' ? [] : [document]);

export const buildKeys = {
  project: (id: string) => ['projects', id, 'builds'] as const,
  latest: (id: string, document: BuildDocument = 'main') =>
    [...buildKeys.project(id), 'latest', ...documentKey(document)] as const,
  successful: (id: string, document: BuildDocument = 'main') =>
    [...buildKeys.latest(id, document), 'ok'] as const,
  build: (id: string) => ['builds', id] as const,
  pdf: (id: string) => ['builds', id, 'pdf'] as const,
};
export function useLatestBuild(id: string, status?: 'ok', document: BuildDocument = 'main') {
  return useQuery({
    queryKey: status === 'ok' ? buildKeys.successful(id, document) : buildKeys.latest(id, document),
    staleTime: 0,
    queryFn: async ({ signal }) => {
      try {
        const { data } = await api.GET('/api/v1/projects/{pid}/builds/latest', {
          params: {
            path: { pid: id },
            query: { status, document: document === 'main' ? undefined : document },
          },
          signal,
        });
        if (!data) throw new ApiError(0, 'invalid_response', 'Не удалось прочитать сборку.');
        return data;
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return null;
        throw error;
      }
    },
  });
}
export function usePdf(id?: string) {
  return useQuery({
    queryKey: buildKeys.pdf(id ?? ''),
    enabled: Boolean(id),
    staleTime: Infinity,
    queryFn: async ({ signal }) => {
      const { data, response } = await api.GET('/api/v1/builds/{bid}/pdf', {
        params: { path: { bid: id! } },
        parseAs: 'blob',
        signal,
      });
      if (!data) throw new ApiError(0, 'invalid_response', 'Сервер не прислал PDF.');
      return {
        blob: data,
        filename: downloadFilename(response.headers.get('Content-Disposition'), 'document.pdf'),
      };
    },
  });
}
