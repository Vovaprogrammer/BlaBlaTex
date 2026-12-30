import type { components } from '@/api/schema';

export type VkrData = components['schemas']['VkrData'];
export type Draft = VkrData & components['schemas']['VkrDataPatch'];

export function updateDraft(previous: Draft, change: VkrData, source: VkrData): Draft {
  const next = { ...previous, ...mergeVkrData(previous, change) };
  // Фоновое обновление запроса не должно менять исходный список под правками.
  if (change.assignment?.rows && !previous.expected_rows) {
    next.expected_rows = source.assignment?.rows ?? [];
  }
  if (change.title?.consultants && !previous.expected_consultants) {
    next.expected_consultants = source.title?.consultants ?? [];
  }
  return next;
}

export function mergeVkrData(initial: VkrData, patch: VkrData): VkrData {
  return {
    title: patch.title ? { ...initial.title, ...patch.title } : initial.title,
    assignment: patch.assignment
      ? { ...initial.assignment, ...patch.assignment }
      : initial.assignment,
  };
}

export function invalidAssignment(data: VkrData) {
  const index = data.assignment?.rows?.findIndex(({ volume_percent }) =>
    volume_percent == null ? false : volume_percent < 0 || volume_percent > 100,
  );
  return index !== undefined && index >= 0
    ? `Укажите объём от 0 до 100% в строке задания № ${index + 1}.`
    : undefined;
}
