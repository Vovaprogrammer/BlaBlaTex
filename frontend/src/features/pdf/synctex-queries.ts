import { useLayoutEffect, useRef } from 'react';
import { useMutation } from '@tanstack/react-query';
import { api } from '@/api/client';
import { ApiError } from '@/api/api-error';
import type { operations } from '@/api/schema';
import type { OpenFileAtLine } from '@/features/editor/editor-navigation';

export type PdfPoint =
  operations['synctex_edit_api_v1_builds__bid__synctex_edit_get']['parameters']['query'];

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
