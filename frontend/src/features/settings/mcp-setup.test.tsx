import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, test, vi } from 'vitest';
import { renderApp } from '@/test/render-app';

const docs = readFileSync(resolve('../docs/mcp.md'), 'utf8').replace(/\r\n/g, '\n');

function documentedConfig(heading: string) {
  const section = docs.split('### ' + heading + '\n')[1] ?? '';
  return JSON.parse(section.split('```json\n')[1]?.split('\n```')[0] ?? '');
}

test('из настроек копируются команды и конфигурации для трёх клиентов', async () => {
  const user = userEvent.setup();
  const write = vi.spyOn(navigator.clipboard, 'writeText');
  try {
    renderApp('/settings');
    const setup = within(await screen.findByRole('region', { name: 'Подключение MCP' }));
    expect(setup.getByRole('link', { name: 'личный токен' })).toHaveAttribute(
      'href',
      '#personal-tokens',
    );
    const copy = async (label: string) => {
      await user.click(setup.getByRole('button', { name: 'Скопировать: ' + label }));
      const field = setup.getByRole<HTMLTextAreaElement>('textbox', { name: label });
      expect(write).toHaveBeenLastCalledWith(field.value);
      return field.value;
    };
    expect(docs).toContain(await copy('Каталог плагинов'));
    expect(docs).toContain(await copy('Установка плагина'));
    expect(await copy('Адрес BlaBlaTex')).toBe(window.location.origin);
    await user.click(setup.getByRole('tab', { name: 'Cursor' }));
    expect(docs).toContain(await copy('Установка пакета'));
    const cursor = await copy('Конфигурация Cursor');
    expect(JSON.parse(cursor.replace(window.location.origin, 'http://localhost:8765'))).toEqual(
      documentedConfig('Cursor'),
    );
    await user.click(setup.getByRole('tab', { name: 'Cursor' }));
    await user.keyboard('{ArrowRight}');
    expect(setup.getByRole('tab', { name: 'OpenCode 2' })).toHaveAttribute('aria-selected', 'true');
    const opencode = await copy('Конфигурация OpenCode 2');
    expect(JSON.parse(opencode.replace(window.location.origin, 'http://localhost:8765'))).toEqual(
      documentedConfig('OpenCode 2'),
    );
    expect(await copy('Проверка OpenCode')).toBe('opencode mcp list');
  } finally {
    write.mockRestore();
  }
});

test('если буфер обмена недоступен, команда выделяется для ручного копирования', async () => {
  const user = userEvent.setup();
  const write = vi.spyOn(navigator.clipboard, 'writeText').mockRejectedValue(new Error('Denied'));
  try {
    renderApp('/settings#mcp-setup');
    const setup = within(await screen.findByRole('region', { name: 'Подключение MCP' }));
    await user.click(setup.getByRole('button', { name: 'Скопировать: Каталог плагинов' }));
    expect(await setup.findByText('Скопируйте выделенный текст вручную.')).toBeVisible();
    const field = setup.getByRole<HTMLTextAreaElement>('textbox', { name: 'Каталог плагинов' });
    expect(field).toHaveFocus();
    await waitFor(() => {
      expect(field.selectionStart).toBe(0);
      expect(field.selectionEnd).toBe(field.value.length);
    });
  } finally {
    write.mockRestore();
  }
});
