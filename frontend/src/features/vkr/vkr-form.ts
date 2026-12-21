import type { components } from '@/api/schema';

export type VkrData = components['schemas']['VkrData'];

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
