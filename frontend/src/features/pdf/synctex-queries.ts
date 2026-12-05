import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { skipToken, useMutation, useQuery } from '@tanstack/react-query';
import { api } from '@/api/client';
import { ApiError } from '@/api/api-error';
import type { components, operations } from '@/api/schema';
import type { EditorCursor, OpenFileAtLine } from '@/features/editor/editor-navigation';
import { buildKeys } from './pdf-queries';

export type PdfPoint =
  operations['synctex_edit_api_v1_builds__bid__synctex_edit_get']['parameters']['query'];
export type SyncTexBox = components['schemas']['SyncTexBox'];

export function useSynctexEdit(bid: string | undefined, openSource: OpenFileAtLine) {
  const active = useRef<AbortController>(null);
  useLayoutEffect(() => () => active.current?.abort(), [bid]);
  const { mutate } = useMutation({
    mutationFn: async ({
      build,
      point,
      signal,
    }: {
      build: string;
      point: PdfPoint;
      signal: AbortSignal;
    }) => {
      const { data } = await api.GET('/api/v1/builds/{bid}/synctex/edit', {
        params: { path: { bid: build }, query: point },
        signal,
      });
      if (!data) throw new ApiError(0, 'invalid_response', 'Не удалось найти исходник по PDF.');
      return data.source;
    },
    onSuccess(source, { signal }) {
      if (source && !signal.aborted) openSource(source.path, source.line);
    },
  });
  return (point: PdfPoint) => {
    if (!bid) return;
    active.current?.abort();
    const request = new AbortController();
    active.current = request;
    mutate({ build: bid, point, signal: request.signal });
  };
}

export function useSynctexView(bid: string | undefined, cursor: EditorCursor | undefined) {
  const [settled, setSettled] = useState<{ bid: string; cursor: EditorCursor }>();
  useEffect(() => {
    if (!bid || !cursor) return;
    const timer = window.setTimeout(() => setSettled({ bid, cursor }), 500);
    return () => window.clearTimeout(timer);
  }, [bid, cursor]);
  const request = settled && settled.bid === bid && settled.cursor === cursor ? settled : undefined;
  const query = useQuery({
    queryKey: request
      ? [...buildKeys.build(request.bid), 'synctex', request.cursor.path, request.cursor.line]
      : ['synctex', 'inactive'],
    staleTime: Infinity,
    gcTime: Infinity,
    queryFn: request
      ? async ({ signal }) => {
          try {
            const { data } = await api.GET('/api/v1/builds/{bid}/synctex/view', {
              params: { path: { bid: request.bid }, query: request.cursor },
              signal,
            });
            if (!data) throw new ApiError(0, 'invalid_response', 'Не удалось найти строку в PDF.');
            return data.boxes;
          } catch (error) {
            if (error instanceof ApiError && [404, 429].includes(error.status)) return [];
            throw error;
          }
        }
      : skipToken,
  });
  return request ? query.data : undefined;
}
