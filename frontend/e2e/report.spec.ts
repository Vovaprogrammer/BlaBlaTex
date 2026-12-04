import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { expect, test } from '@playwright/test';
import type { components } from '../src/api/schema';

test('новый пользователь создаёт отчёт из материалов и скачивает PDF', async ({
  page,
}, testInfo) => {
  const fileName = 'исходные-данные.txt';

  await test.step('Зарегистрироваться и открыть проекты', async () => {
    const email = `e2e-${randomUUID()}@example.com`;
    const password = `E2e!${randomUUID()}`;
    await page.goto('/register');
    await page.getByLabel('Email', { exact: true }).fill(email);
    await page.getByLabel('Пароль', { exact: true }).fill(password);
    await page.getByLabel('Повторите пароль').fill(password);
    await page.getByRole('checkbox', { name: /согласен на обработку/ }).check();
    await page.getByRole('button', { name: 'Зарегистрироваться' }).click();
    await expect(page.getByRole('heading', { name: 'Профиль', exact: true })).toBeVisible();
    await page
      .getByRole('navigation', { name: 'Разделы приложения' })
      .getByRole('link', { name: 'Проекты', exact: true })
      .click();
  });

  await test.step('Создать проект и отправить материал через мастер', async () => {
    await page.getByRole('button', { name: 'Новый проект' }).click();
    const wizard = page.getByRole('dialog', { name: 'Новый проект' });
    const next = wizard.getByRole('button', { name: 'Далее' });
    await next.click();
    await wizard.getByLabel('Шаблон документа').selectOption('mtuci-lab');
    await next.click();
    await wizard.getByLabel('Название проекта').fill('Сквозной тест отчёта');
    await wizard.getByLabel('Дисциплина').fill('Информатика');
    await wizard.getByLabel('Номер работы').fill('1');
    await wizard.getByLabel('Тема работы').fill('Обработка тестовых данных');
    await next.click();

    const chooser = page.waitForEvent('filechooser');
    await wizard.getByRole('button', { name: 'Выбрать файлы' }).click();
    await (
      await chooser
    ).setFiles({
      name: fileName,
      mimeType: 'text/plain',
      buffer: Buffer.from('Тестовые значения: 2, 3, 5. Сумма: 10.\n'),
    });
    await expect(wizard.getByText(fileName, { exact: true })).toBeVisible();
    const upload = page.waitForResponse(
      (response) =>
        response.request().method() === 'POST' &&
        new URL(response.url()).pathname.endsWith('/upload'),
    );
    await wizard.getByRole('button', { name: 'Создать проект' }).click();
    const response = await upload;
    expect(response.ok()).toBe(true);
    const uploaded: components['schemas']['UploadResult'] = await response.json();
    expect(uploaded.items.map(({ path }) => path)).toContain(`materials/${fileName}`);
    await expect(page).toHaveURL(/\/projects\/[\da-f-]+$/);
  });

  await test.step('Дождаться ответа агента и проверить собранный PDF', async () => {
    const chat = page.getByRole('region', { name: 'Сообщения' });
    await expect(chat.getByText('Сделай отчёт по загруженным материалам')).toBeVisible();
    await expect(chat.getByText('Тестовый сценарий выполнен, PDF собран.')).toBeVisible({
      timeout: 90_000,
    });

    const preview = page.getByRole('region', { name: 'Предпросмотр PDF' });
    await preview.getByRole('button', { name: 'Следующая страница' }).click();
    await expect(preview.getByLabel('Страница 2', { exact: true })).toContainText(
      /Сценарий:\s*готово\./,
    );

    const download = page.waitForEvent('download');
    await page.getByRole('button', { name: 'Скачать PDF', exact: true }).click();
    const file = await download;
    expect(file.suggestedFilename()).toMatch(/\.pdf$/i);
    const path = testInfo.outputPath('report.pdf');
    await file.saveAs(path);
    const pdf = await readFile(path);
    expect(pdf.subarray(0, 5).toString('ascii')).toBe('%PDF-');
  });
});
