import { skipToken, useQuery } from '@tanstack/react-query';
import { api } from '@/api/client';
import { ApiError, isRecord } from '@/api/api-error';
import type { components } from '@/api/schema';
import { errorMessage } from '@/app/query-client';
import { downloadBlob, downloadFilename } from '@/lib/download';
import type { VkrData } from './vkr-form';

type Scan = components['schemas']['VkrScanOut'];
export const defensePaths = {
  slides: 'defense/slides.tex',
  handout: 'defense/handout.tex',
  slide_content: 'defense/slides-content.tex',
  speech: 'defense/speech.md',
} satisfies components['schemas']['DefenseMaterials'];

export type ScanSlot = Scan['slot'];
export const scanSlots = {
  title: 'Титул',
  assignment: 'Задание',
  supervisor_review: 'Отзыв руководителя',
  review: 'Рецензия',
} satisfies Record<ScanSlot, string>;
const dataPath = '/api/v1/projects/{pid}/vkr';
const scansPath = '/api/v1/projects/{pid}/vkr/scans';
const scanPath = '/api/v1/projects/{pid}/vkr/scans/{slot}';
export const vkrKey = (id: string) => ['projects', id, 'vkr'] as const;
export const vkrScansKey = (id: string) => [...vkrKey(id), 'scans'] as const;
export const vkrOutlineKey = (id: string) => [...vkrKey(id), 'outline'] as const;

export async function fetchVkrOutline(pid: string, signal?: AbortSignal) {
  const { data } = await api.GET('/api/v1/projects/{pid}/vkr/outline', {
    params: { path: { pid } },
    signal,
  });
  if (!data) throw new ApiError(0, 'invalid_response', 'Не удалось прочитать оглавление.');
  return data;
}

export function useVkrOutline(pid: string, enabled: boolean) {
  return useQuery({
    queryKey: vkrOutlineKey(pid),
    queryFn: enabled ? ({ signal }) => fetchVkrOutline(pid, signal) : skipToken,
  });
}

export type VkrHeading = { sectionId: string; revision: string };

export function useVkrPage(pid: string, heading?: VkrHeading, buildId?: string) {
  return useQuery({
    queryKey: [...vkrKey(pid), 'page', heading?.revision, heading?.sectionId, buildId],
    staleTime: 0,
    queryFn:
      heading && buildId
        ? async ({ signal }) => {
            const { data } = await api.GET('/api/v1/projects/{pid}/vkr/outline/{section_id}/page', {
              params: {
                path: { pid, section_id: heading.sectionId },
                query: { build_id: buildId, source_revision: heading.revision },
              },
              signal,
            });
            if (!data)
              throw new ApiError(0, 'invalid_response', 'Не удалось найти страницу раздела.');
            return data;
          }
        : skipToken,
  });
}

export function vkrError(error: unknown) {
  if (error instanceof ApiError && Array.isArray(error.details.errors)) {
    const issue = error.details.errors.find(
      (item) => isRecord(item) && typeof item.message === 'string',
    );
    if (isRecord(issue) && typeof issue.message === 'string') return issue.message;
  }
  return errorMessage(error);
}

export function useVkrData(pid: string) {
  return useQuery({
    queryKey: vkrKey(pid),
    queryFn: async ({ signal }) => {
      const { data } = await api.GET(dataPath, { params: { path: { pid } }, signal });
      if (!data) throw new ApiError(0, 'invalid_response', 'Не удалось прочитать данные ВКР.');
      return data;
    },
  });
}

export async function saveVkrData(pid: string, patch: VkrData) {
  const { data } = await api.PATCH(dataPath, { params: { path: { pid } }, body: patch });
  if (!data)
    throw new ApiError(0, 'invalid_response', 'Сервер не подтвердил сохранение данных ВКР.');
  return data;
}

export function useVkrScans(pid: string) {
  return useQuery({
    queryKey: vkrScansKey(pid),
    queryFn: async ({ signal }) => {
      const { data } = await api.GET(scansPath, { params: { path: { pid } }, signal });
      if (!data) throw new ApiError(0, 'invalid_response', 'Не удалось прочитать список сканов.');
      return data.items;
    },
  });
}

export type ScanAction =
  { kind: 'upload'; slot: ScanSlot; file: File } | { kind: 'remove' | 'download'; slot: ScanSlot };

export async function changeVkrScan(pid: string, action: ScanAction, current: () => boolean) {
  const params = { path: { pid, slot: action.slot } };
  if (action.kind === 'remove') {
    await api.DELETE(scanPath, { params });
  } else if (action.kind === 'download') {
    const { data, response } = await api.GET(scanPath, {
      params,
      parseAs: 'blob',
      cache: 'no-store',
    });
    if (!data) throw new ApiError(0, 'invalid_response', 'Сервер не прислал скан.');
    if (current())
      downloadBlob(data, downloadFilename(response.headers.get('Content-Disposition'), 'scan'));
  } else if (action.kind === 'upload') {
    const { file } = action;
    if (!file.size) throw new ApiError(422, 'validation_error', 'Выберите непустой файл.');
    if (file.size > 20 * 1024 ** 2)
      throw new ApiError(413, 'payload_too_large', 'Размер скана не должен превышать 20 МБ.');
    if (!/\.(pdf|png|jpe?g)$/i.test(file.name))
      throw new ApiError(415, 'unsupported_media_type', 'Выберите файл PDF, PNG или JPEG.');
    const form = new FormData();
    form.set('file', file, file.name);
    const { data } = await api.PUT(scanPath, {
      params,
      body: { file: file.name },
      bodySerializer: () => form,
    });
    if (!data) throw new ApiError(0, 'invalid_response', 'Сервер не подтвердил загрузку скана.');
  }
}
