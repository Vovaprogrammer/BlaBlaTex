import { useRef, useState } from 'react';
import { Copy } from 'lucide-react';
import { Tabs } from 'radix-ui';
import { Button } from '@/components/ui/button';
import { textLinkClass } from '@/lib/utils';

const docsUrl = 'https://github.com/Vovaprogrammer/BlaBlaTex/blob/develop/docs/mcp.md';
const uvUrl = 'https://docs.astral.sh/uv/getting-started/installation/';
const installPackage =
  'uv tool install --from "git+https://github.com/Vovaprogrammer/BlaBlaTex@develop#subdirectory=mcp/blablatex-mcp" blablatex-mcp';
const addMarketplace = '/plugin marketplace add Vovaprogrammer/BlaBlaTex#develop';
const installPlugin = '/plugin install blablatex@blablatex-marketplace';
const clientNames = [
  ['claude', 'Claude Code'],
  ['cursor', 'Cursor'],
  ['opencode', 'OpenCode 2'],
] as const;

export function McpSetup() {
  const siteUrl = window.location.origin;
  const cursorConfig = JSON.stringify(
    {
      mcpServers: {
        blablatex: {
          type: 'stdio',
          command: 'blablatex-mcp',
          env: {
            BLABLATEX_URL: siteUrl,
            BLABLATEX_TOKEN: '${env:BLABLATEX_TOKEN}',
          },
        },
      },
    },
    null,
    2,
  );
  const openCodeConfig = JSON.stringify(
    {
      mcp: {
        servers: {
          blablatex: {
            type: 'local',
            command: ['blablatex-mcp'],
            environment: {
              BLABLATEX_URL: siteUrl,
              BLABLATEX_TOKEN: '{env:BLABLATEX_TOKEN}',
            },
          },
        },
      },
    },
    null,
    2,
  );
  return (
    <section
      aria-labelledby="mcp-setup"
      className="min-w-0 space-y-4 rounded-2xl border bg-card p-5 sm:p-6"
    >
      <h2 id="mcp-setup" className="text-xl font-bold">
        Подключение MCP
      </h2>
      <p className="text-sm text-muted-foreground">
        Подключите ИИ-агента к проектам BlaBlaTex. Для подключения установите{' '}
        <a className={textLinkClass} href={uvUrl} target="_blank" rel="noreferrer">
          uv
        </a>{' '}
        и создайте{' '}
        <a className={textLinkClass} href="#personal-tokens">
          личный токен
        </a>
        . Скопируйте токен при создании.
      </p>
      <Tabs.Root defaultValue="claude">
        <Tabs.List aria-label="MCP-клиент" className="flex flex-wrap gap-1 border-b pb-2">
          {clientNames.map(([id, name]) => (
            <Tabs.Trigger key={id} value={id} asChild>
              <Button
                variant="ghost"
                className="data-[state=active]:bg-secondary data-[state=active]:text-secondary-foreground"
              >
                {name}
              </Button>
            </Tabs.Trigger>
          ))}
        </Tabs.List>
        <Tabs.Content value="claude" className="space-y-3 pt-4">
          <p className="text-sm">
            Откройте папку работы в Claude Code и выполните команды по очереди.
          </p>
          <CopySnippet label="Каталог плагинов" value={addMarketplace} />
          <CopySnippet label="Установка плагина" value={installPlugin} />
          <p className="text-sm">
            В настройках плагина укажите токен и адрес BlaBlaTex. Для подготовки отчёта доступна
            команда <code>/blablatex:lab-report</code>.
          </p>
          <CopySnippet label="Адрес BlaBlaTex" value={siteUrl} />
        </Tabs.Content>
        <Tabs.Content value="cursor" className="space-y-3 pt-4">
          <CopySnippet label="Установка пакета" value={installPackage} />
          <p className="text-sm">
            Перед запуском Cursor задайте <code>BLABLATEX_TOKEN</code> в его окружении. Добавьте
            сервер в <code>.cursor/mcp.json</code> внутри папки работы.
          </p>
          <CopySnippet label="Конфигурация Cursor" value={cursorConfig} />
          <p className="text-sm">
            В настройках MCP проверьте, что сервер <code>blablatex</code> подключён.
          </p>
        </Tabs.Content>
        <Tabs.Content value="opencode" className="space-y-3 pt-4">
          <CopySnippet label="Установка пакета" value={installPackage} />
          <p className="text-sm">
            Перед запуском OpenCode задайте <code>BLABLATEX_TOKEN</code> в его окружении. Добавьте
            сервер в <code>.opencode/opencode.json</code> внутри папки работы.
          </p>
          <CopySnippet label="Конфигурация OpenCode 2" value={openCodeConfig} />
          <CopySnippet label="Проверка OpenCode" value="opencode mcp list" />
        </Tabs.Content>
      </Tabs.Root>
      <a className={textLinkClass} href={docsUrl} target="_blank" rel="noreferrer">
        Полная инструкция по подключению
      </a>
    </section>
  );
}

function CopySnippet({ label, value }: { label: string; value: string }) {
  const [status, setStatus] = useState<'copied' | 'failed'>();
  const field = useRef<HTMLTextAreaElement>(null);
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setStatus('copied');
    } catch {
      field.current?.focus();
      field.current?.select();
      setStatus('failed');
    }
  }
  return (
    <div className="space-y-2 rounded-xl border bg-secondary/30 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-medium">{label}</p>
        <Button
          type="button"
          size="sm"
          variant="outline"
          aria-label={'Скопировать: ' + label}
          onClick={() => void copy()}
        >
          <Copy className="size-4" aria-hidden="true" />
          Скопировать
        </Button>
      </div>
      <textarea
        ref={field}
        aria-label={label}
        className="w-full resize-none overflow-x-auto rounded-md border bg-background px-2 py-1 font-mono text-xs leading-5 focus-visible:outline-2 focus-visible:outline-ring"
        spellCheck={false}
        readOnly
        wrap="off"
        rows={value.split('\n').length}
        value={value}
      />
      {status === 'copied' && (
        <p role="status" className="text-sm">
          Скопировано
        </p>
      )}
      {status === 'failed' && (
        <p role="status" className="text-sm text-muted-foreground">
          Скопируйте выделенный текст вручную.
        </p>
      )}
    </div>
  );
}
