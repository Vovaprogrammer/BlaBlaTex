import { useState } from 'react';
import { Dialog } from 'radix-ui';
import { Plus } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { FormField } from '@/components/form-field';
import { ErrorState, LoadingState } from '@/components/screen-state';
import { useVkrSources } from '@/features/vkr/sources/source-queries';
import type { ProjectFile } from '@/features/workspace/file-tree-data';
import { documentBounds } from './latex-blocks';
import {
  placeInsertion,
  validLatexLabel,
  type InsertionAnchor,
  type LatexInsert,
} from './latex-insert';

const kinds = [
  ['heading', 'Заголовок'],
  ['bold', 'Полужирный текст'],
  ['italic', 'Курсив'],
  ['list', 'Список'],
  ['table', 'Таблица'],
  ['math', 'Формула'],
  ['figure', 'Рисунок'],
  ['quote', 'Цитата'],
  ['reference', 'Перекрёстная ссылка'],
  ['cite', 'Ссылка на источник'],
] as const;
type Kind = (typeof kinds)[number][0];
const fieldClass =
  'min-h-10 w-full rounded-lg border bg-secondary px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-ring';

export function LatexToolbar({
  projectId,
  value,
  files,
  disabled,
  getAnchor,
  onApply,
}: {
  projectId: string;
  value: string;
  files: ProjectFile[];
  disabled: boolean;
  getAnchor: () => InsertionAnchor;
  onApply: (source: string, offset: number) => void;
}) {
  const [dialog, setDialog] = useState<{ value: string; anchor: InsertionAnchor }>();
  const [kind, setKind] = useState<Kind>('heading');
  const [error, setError] = useState('');
  const [rows, setRows] = useState(2);
  const [columns, setColumns] = useState(2);
  const [manualCite, setManualCite] = useState(false);
  const sources = useVkrSources(projectId, Boolean(dialog && kind === 'cite' && !manualCite));
  const figures = files.filter(
    (file) =>
      file.kind === 'binary' &&
      (file.mime === 'image/png' ||
        file.mime === 'image/jpeg' ||
        (file.mime === 'application/pdf' && file.role === 'source')),
  );
  const needsLabel = ['figure', 'table', 'math', 'reference'].includes(kind);
  return (
    <Dialog.Root
      open={Boolean(dialog)}
      onOpenChange={(open) => {
        if (open) {
          setKind('heading');
          setRows(2);
          setColumns(2);
          setManualCite(false);
          setError('');
          setDialog({ value, anchor: getAnchor() });
        } else setDialog(undefined);
      }}
    >
      <Dialog.Trigger asChild>
        <Button size="sm" variant="outline" disabled={disabled}>
          <Plus className="size-4" aria-hidden="true" />
          Вставить
        </Button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-40 bg-black/60" />
        <Dialog.Content
          className="fixed top-1/2 left-1/2 z-50 max-h-[90svh] w-[calc(100%-2rem)] max-w-xl -translate-x-1/2 -translate-y-1/2 overflow-auto rounded-2xl border bg-card p-5 shadow-xl"
          aria-describedby={undefined}
        >
          <Dialog.Title className="text-xl font-semibold">Вставить элемент</Dialog.Title>
          <form
            className="mt-4 space-y-4"
            onSubmit={(event) => {
              event.preventDefault();
              if (!dialog || disabled) return;
              if (dialog.value !== value) {
                setError('Исходник изменился. Откройте вставку заново.');
                return;
              }
              const form = new FormData(event.currentTarget);
              const read = (name: string) => String(form.get(name) ?? '').trim();
              const label =
                kind === 'cite' && !manualCite
                  ? (sources.data?.find((source) => source.id === read('source'))?.cite_key ?? '')
                  : read('label');
              if (label && !validLatexLabel(label)) {
                setError('Используйте буквы, цифры, дефис, точку, подчёркивание или двоеточие.');
                return;
              }
              const text = read('text');
              const caption = read('caption');
              let element: LatexInsert;
              switch (kind) {
                case 'heading': {
                  const level = read('level');
                  element = {
                    kind,
                    level: level === 'subsection' || level === 'subsubsection' ? level : 'section',
                    text,
                  };
                  break;
                }
                case 'bold':
                case 'italic':
                case 'quote':
                  element = { kind, text };
                  break;
                case 'list':
                  element = {
                    kind,
                    numbered: read('numbered') === 'yes',
                    items: text
                      .split(/\r?\n/)
                      .map((item) => item.trim())
                      .filter(Boolean),
                  };
                  break;
                case 'table':
                  element = {
                    kind,
                    label,
                    caption,
                    rows: Array.from({ length: rows }, (_, row) =>
                      Array.from({ length: columns }, (_, column) =>
                        read('cell-' + row + '-' + column),
                      ),
                    ),
                  };
                  break;
                case 'figure': {
                  const path = String(form.get('path') ?? '');
                  if (!figures.some((file) => file.path === path)) {
                    setError('Выберите рисунок из файлов проекта.');
                    return;
                  }
                  element = { kind, label, caption, path };
                  break;
                }
                case 'math':
                  if (/\\(?:begin|end|label)\s*\{|(?<!\\)\$/.test(text)) {
                    setError('Введите выражение без знаков $ и внешнего окружения.');
                    return;
                  }
                  element = { kind, label, expression: text };
                  break;
                case 'reference':
                  if (!label) return;
                  element = {
                    kind: 'reference',
                    label,
                    command: read('refType') === 'eqref' ? 'eqref' : 'ref',
                  };
                  break;
                case 'cite': {
                  if (!label) {
                    setError('Выберите источник.');
                    return;
                  }
                  const pages = read('pages');
                  if (pages && !/^\d{1,6}(?:\s*[-–]\s*\d{1,6})?$/.test(pages)) {
                    setError('Укажите страницу или диапазон, например 12–15.');
                    return;
                  }
                  element = {
                    kind: 'reference',
                    label,
                    command: 'cite',
                    pages: pages.replace(/\s*[-–]\s*/g, '--'),
                  };
                  break;
                }
              }
              if (
                (['heading', 'quote', 'bold', 'italic', 'list', 'math'].includes(kind) && !text) ||
                ((kind === 'table' || kind === 'figure') && !caption)
              ) {
                setError('Заполните текст элемента.');
                return;
              }
              const next = placeInsertion(value, element, dialog.anchor, documentBounds(value));
              onApply(next.source, next.offset);
              setDialog(undefined);
            }}
          >
            <label className="block space-y-1 text-sm font-medium">
              <span>Тип элемента</span>
              <select
                className={fieldClass}
                value={kind}
                onChange={(event) => {
                  const chosen = kinds.find(([value]) => value === event.target.value);
                  if (chosen) setKind(chosen[0]);
                  setError('');
                }}
              >
                {kinds.map(([key, title]) => (
                  <option key={key} value={key}>
                    {title}
                  </option>
                ))}
              </select>
            </label>
            <div key={kind} className="space-y-3">
              {kind === 'heading' && (
                <label className="block space-y-1 text-sm font-medium">
                  <span>Уровень заголовка</span>
                  <select name="level" className={fieldClass}>
                    <option value="section">Раздел</option>
                    <option value="subsection">Подраздел</option>
                    <option value="subsubsection">Подзаголовок</option>
                  </select>
                </label>
              )}
              {(['heading', 'bold', 'italic'] as Kind[]).includes(kind) && (
                <FormField
                  name="text"
                  label={kind === 'heading' ? 'Заголовок' : 'Текст'}
                  required
                  defaultValue={kind === 'heading' ? '' : dialog?.anchor.sample}
                />
              )}
              {kind === 'list' && (
                <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" name="numbered" value="yes" /> Нумеровать пункты
                </label>
              )}
              {(kind === 'list' || kind === 'quote' || kind === 'math') && (
                <label className="block space-y-1 text-sm font-medium">
                  <span>
                    {kind === 'list'
                      ? 'Пункты списка, по одному на строку'
                      : kind === 'quote'
                        ? 'Текст цитаты'
                        : 'Выражение LaTeX'}
                  </span>
                  <textarea name="text" rows={3} className={fieldClass} required />
                </label>
              )}
              {kind === 'table' && (
                <>
                  <div className="grid grid-cols-2 gap-3">
                    <label className="space-y-1 text-sm font-medium">
                      <span>Строки</span>
                      <select
                        className={fieldClass}
                        value={rows}
                        onChange={(event) => setRows(Number(event.target.value))}
                      >
                        {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => (
                          <option key={n}>{n}</option>
                        ))}
                      </select>
                    </label>
                    <label className="space-y-1 text-sm font-medium">
                      <span>Столбцы</span>
                      <select
                        className={fieldClass}
                        value={columns}
                        onChange={(event) => setColumns(Number(event.target.value))}
                      >
                        {[1, 2, 3, 4, 5, 6].map((n) => (
                          <option key={n}>{n}</option>
                        ))}
                      </select>
                    </label>
                  </div>
                  <div className="overflow-auto">
                    {Array.from({ length: rows }, (_, row) => (
                      <div key={row} className="flex gap-1">
                        {Array.from({ length: columns }, (_, column) => (
                          <input
                            key={column}
                            name={'cell-' + row + '-' + column}
                            aria-label={'Строка ' + (row + 1) + ', столбец ' + (column + 1)}
                            className={fieldClass + ' min-w-20'}
                          />
                        ))}
                      </div>
                    ))}
                  </div>
                </>
              )}
              {kind === 'figure' && (
                <label className="block space-y-1 text-sm font-medium">
                  <span>Файл рисунка</span>
                  <select name="path" className={fieldClass} defaultValue="" required>
                    <option value="" disabled>
                      {figures.length ? 'Выберите файл' : 'Сначала загрузите рисунок в проект'}
                    </option>
                    {figures.map((file) => (
                      <option key={file.path} value={file.path}>
                        {file.path}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {(kind === 'figure' || kind === 'table') && (
                <FormField name="caption" label="Подпись" required />
              )}
              {kind === 'reference' && (
                <label className="block space-y-1 text-sm font-medium">
                  <span>Вид ссылки</span>
                  <select name="refType" className={fieldClass}>
                    <option value="ref">Номер элемента</option>
                    <option value="eqref">Номер формулы в скобках</option>
                  </select>
                </label>
              )}
              {needsLabel && (
                <FormField name="label" label="Метка" required={kind === 'reference'} />
              )}
              {kind === 'cite' && (
                <>
                  {!manualCite && (
                    <>
                      {sources.isPending && <LoadingState>Загружаем источники…</LoadingState>}
                      {sources.isError && (
                        <ErrorState
                          error={sources.error}
                          retry={() => void sources.refetch()}
                          retrying={sources.isFetching}
                        />
                      )}
                      {sources.data?.length === 0 && (
                        <p className="text-sm text-muted-foreground">
                          Добавьте запись во вкладке «Источники».
                        </p>
                      )}
                      {!!sources.data?.length && (
                        <label className="block space-y-1 text-sm font-medium">
                          <span>Источник из библиотеки</span>
                          <select className={fieldClass} name="source" defaultValue="" required>
                            <option value="" disabled>
                              Выберите источник
                            </option>
                            {sources.data.map((source) => (
                              <option key={source.id} value={source.id}>
                                {[
                                  source.record.title,
                                  source.record.authors?.[0],
                                  source.record.year,
                                ]
                                  .filter(Boolean)
                                  .join(' · ')}
                              </option>
                            ))}
                          </select>
                        </label>
                      )}
                    </>
                  )}
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={manualCite}
                      onChange={(event) => {
                        setManualCite(event.target.checked);
                        setError('');
                      }}
                    />{' '}
                    Использовать ключ из references.bib
                  </label>
                  {manualCite && <FormField name="label" label="Ключ источника" required />}
                  <FormField
                    name="pages"
                    label="Страница или диапазон"
                    maxLength={20}
                    placeholder="12–15"
                  />
                </>
              )}
            </div>
            {error && (
              <p role="alert" className="text-sm text-destructive">
                {error}
              </p>
            )}
            <div className="flex justify-end gap-2">
              <Dialog.Close asChild>
                <Button type="button" variant="outline">
                  Отмена
                </Button>
              </Dialog.Close>
              <Button
                type="submit"
                disabled={
                  disabled ||
                  (kind === 'figure' && !figures.length) ||
                  (kind === 'cite' && !manualCite && !sources.data?.length)
                }
              >
                Вставить элемент
              </Button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
