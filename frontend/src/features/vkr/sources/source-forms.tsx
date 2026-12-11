import { useState, type FormEvent } from 'react';
import { Button } from '@/components/ui/button';
import { FormField } from '@/components/form-field';
import { ErrorState, LoadingState } from '@/components/screen-state';
import type { MaterialUpload } from '@/features/materials/use-material-upload';
import type { ProjectFile } from '@/features/workspace/file-tree-data';
import { vkrError } from '../vkr-queries';
import {
  useResolveSource,
  useSourceCatalog,
  type Candidate,
  type Lookup,
  type Source,
  type SourceChange,
  type SourceRecord,
} from './source-queries';

const selectClass =
  'min-h-10 w-full rounded-lg border bg-secondary px-2 py-2 text-sm focus-visible:outline-2 focus-visible:outline-ring';
const kinds: Record<SourceRecord['kind'], string> = {
  book: 'Книга',
  article: 'Статья',
  standard: 'Стандарт',
  law: 'Закон',
  thesis: 'Диссертация',
  website: 'Сайт',
};
const methods: Record<Candidate['method'], string> = {
  manual: 'Ручной ввод',
  crossref: 'Crossref',
  openalex: 'OpenAlex',
  website: 'Сайт',
  pdf: 'PDF',
};
const pdfStatuses = {
  pending: 'Текст извлекается',
  ready: 'Текст доступен',
  failed: 'Текст не извлечён',
  stale: 'PDF обновлён',
};
const extraFields = [
  ['publication', 'Издание / журнал'],
  ['publisher', 'Издатель'],
  ['volume', 'Том'],
  ['issue', 'Номер выпуска'],
  ['pages', 'Страницы публикации'],
  ['doi', 'DOI'],
  ['isbn', 'ISBN'],
] as const;

export function SourceSummary({ source }: { source: Candidate | Source }) {
  const { record } = source;
  const details = [record.authors?.join(', '), record.year, record.publication]
    .filter(Boolean)
    .join(' · ');
  const pdf = 'pdf' in source ? source.pdf : undefined;
  return (
    <div className="min-w-0 space-y-1 break-words">
      <p className="font-medium">{record.title}</p>
      {details && <p className="text-sm text-muted-foreground">{details}</p>}
      <p className="text-xs text-muted-foreground">
        {methods[source.method]} · {kinds[record.kind]}
        {source.needs_review && ' · Требует сверки'}
      </p>
      {pdf && (
        <p className="text-xs text-muted-foreground" title={pdf.path}>
          PDF · {pdfStatuses[pdf.status]}
        </p>
      )}
      {'id' in source && !pdf && <p className="text-xs text-muted-foreground">PDF не привязан</p>}
    </div>
  );
}

function readForm(event: FormEvent<HTMLFormElement>) {
  event.preventDefault();
  const data = new FormData(event.currentTarget);
  return (key: string) => String(data.get(key) ?? '').trim();
}

function PdfSelect({
  files,
  value,
  onChange,
  required,
  disabled,
}: {
  files: ProjectFile[];
  value: string;
  onChange: (path: string) => void;
  required?: boolean;
  disabled?: boolean;
}) {
  return (
    <label className="block space-y-1 text-sm font-medium">
      <span>PDF из материалов</span>
      <select
        className={selectClass}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        required={required}
        disabled={disabled}
      >
        <option value="">{required ? 'Выберите PDF' : 'Без PDF'}</option>
        {value && !files.some((file) => file.path === value) && (
          <option value={value}>{value}</option>
        )}
        {files.map((file) => (
          <option key={file.path} value={file.path}>
            {file.path}
          </option>
        ))}
      </select>
    </label>
  );
}

export function RecordForm({
  source,
  files,
  busy,
  onSave,
}: {
  source?: Source;
  files: ProjectFile[];
  busy: boolean;
  onSave: (change: SourceChange) => void;
}) {
  const record = source?.record;
  const [pdf, setPdf] = useState(source?.pdf?.path ?? '');
  const [kind, setKind] = useState<SourceRecord['kind']>(record?.kind ?? 'book');
  return (
    <form
      className="space-y-3"
      onSubmit={(event) => {
        const read = readForm(event);
        const title = read('title');
        if (!title || busy) return;
        const next: SourceRecord = {
          kind,
          title,
          authors: read('authors')
            .split(/\r?\n/)
            .map((author) => author.trim())
            .filter(Boolean),
          year: read('year') ? Number(read('year')) : null,
          url: read('url') || null,
          accessed_on: read('accessed_on') || null,
        };
        for (const [key] of extraFields) next[key] = read(key) || null;
        if (source) {
          const original = source.record;
          const sameRecord =
            JSON.stringify(next.authors) === JSON.stringify(original.authors ?? []) &&
            Object.keys(next).every(
              (key) =>
                key === 'authors' ||
                (next[key as keyof SourceRecord] ?? null) ===
                  (original[key as keyof SourceRecord] ?? null),
            );
          const body = {
            ...(sameRecord ? {} : { record: next }),
            ...(pdf !== (source.pdf?.path ?? '') || source.pdf?.status === 'stale'
              ? { pdf_path: pdf || null }
              : {}),
          };
          onSave({ kind: 'update', id: source.id, body });
        } else
          onSave({
            kind: 'add',
            body: { source: { method: 'manual', record: next }, pdf_path: pdf || null },
          });
      }}
    >
      <fieldset disabled={busy} className="min-w-0 space-y-3">
        <label className="block space-y-1 text-sm font-medium">
          <span>Тип источника</span>
          <select
            className={selectClass}
            value={kind}
            onChange={(event) => setKind(event.target.value as SourceRecord['kind'])}
          >
            {Object.entries(kinds).map(([key, title]) => (
              <option key={key} value={key}>
                {title}
              </option>
            ))}
          </select>
        </label>
        <FormField
          name="title"
          label="Название"
          required
          maxLength={500}
          defaultValue={record?.title}
        />
        <label className="block space-y-1 text-sm font-medium">
          <span>Авторы, по одному на строку</span>
          <textarea
            name="authors"
            rows={2}
            className={selectClass}
            defaultValue={record?.authors?.join('\n')}
          />
        </label>
        <FormField
          name="year"
          type="number"
          min={1}
          max={9999}
          label="Год"
          defaultValue={record?.year ?? ''}
        />
        <details className="space-y-2 rounded-lg border p-3">
          <summary className="cursor-pointer text-sm font-medium">Библиографические поля</summary>
          <div className="grid gap-3 sm:grid-cols-2">
            {extraFields.map(([key, title]) => (
              <FormField
                key={key}
                name={key}
                label={title}
                maxLength={250}
                defaultValue={record?.[key] ?? ''}
              />
            ))}
            <FormField
              name="url"
              type="url"
              label="Адрес сайта"
              maxLength={2048}
              defaultValue={record?.url ?? ''}
            />
            <FormField
              name="accessed_on"
              type="date"
              label="Дата обращения"
              defaultValue={record?.accessed_on ?? ''}
            />
          </div>
        </details>
        <PdfSelect files={files} value={pdf} onChange={setPdf} />
        <Button type="submit">{source ? 'Сохранить изменения' : 'Добавить источник'}</Button>
      </fieldset>
    </form>
  );
}

export function CatalogForm({
  pid,
  busy,
  onSave,
}: {
  pid: string;
  busy: boolean;
  onSave: (change: SourceChange) => void;
}) {
  const [by, setBy] = useState<'title' | 'doi' | 'isbn'>('title');
  const [query, setQuery] = useState<{ by: typeof by; query: string }>();
  const result = useSourceCatalog(pid, query);
  return (
    <div className="space-y-3">
      <form
        className="space-y-3"
        onSubmit={(event) => {
          const value = readForm(event)('query');
          if (value) setQuery({ by, query: value });
        }}
      >
        <label className="block space-y-1 text-sm font-medium">
          <span>Искать по</span>
          <select
            className={selectClass}
            value={by}
            onChange={(event) => setBy(event.target.value as typeof by)}
          >
            <option value="title">Названию</option>
            <option value="doi">DOI</option>
            <option value="isbn">ISBN</option>
          </select>
        </label>
        <FormField name="query" label="Поисковый запрос" required maxLength={250} />
        <Button type="submit" disabled={busy || result.isFetching}>
          Найти
        </Button>
      </form>
      {result.isFetching && <LoadingState>Ищем в каталогах…</LoadingState>}
      {result.isError && (
        <ErrorState
          error={result.error}
          retry={() => void result.refetch()}
          retrying={result.isFetching}
        />
      )}
      {result.data && (
        <>
          {!!result.data.unavailable.length && (
            <p role="status" className="text-sm text-muted-foreground">
              Временно недоступны:{' '}
              {result.data.unavailable.map((method) => methods[method]).join(', ')}.
            </p>
          )}
          {!result.data.items.length && (
            <p className="text-sm text-muted-foreground">Источники не найдены.</p>
          )}
          <ul className="space-y-2">
            {result.data.items.map((candidate) => {
              const { method, external_id } = candidate;
              if ((method !== 'crossref' && method !== 'openalex') || !external_id) return null;
              return (
                <li key={method + ':' + external_id} className="space-y-2 rounded-lg border p-3">
                  <SourceSummary source={candidate} />
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    aria-label={'Добавить: ' + candidate.record.title}
                    disabled={busy}
                    onClick={() =>
                      onSave({ kind: 'add', body: { source: { method, external_id } } })
                    }
                  >
                    Добавить
                  </Button>
                </li>
              );
            })}
          </ul>
        </>
      )}
    </div>
  );
}

export function LookupForm({
  pid,
  method,
  files,
  upload,
  busy,
  onSave,
}: {
  pid: string;
  method: 'pdf' | 'website';
  files: ProjectFile[];
  upload: MaterialUpload;
  busy: boolean;
  onSave: (change: SourceChange) => void;
}) {
  const [pdf, setPdf] = useState('');
  const [result, setResult] = useState<{ source: Lookup; candidate: Candidate }>();
  const resolve = useResolveSource(pid);
  const [url, setUrl] = useState('');
  const selectedFile = files.find((file) => file.path === pdf);
  const blocked = busy || resolve.isPending || upload.isPending;
  return (
    <div className="space-y-3">
      <form
        className="space-y-3"
        onSubmit={(event) => {
          event.preventDefault();
          if (blocked) return;
          const source =
            method === 'website'
              ? ({ method, url: url.trim() } as const)
              : selectedFile
                ? ({ method, path: selectedFile.path, version: selectedFile.version } as const)
                : undefined;
          if (!source) return;
          setResult(undefined);
          resolve.mutate(source, { onSuccess: (candidate) => setResult({ source, candidate }) });
        }}
      >
        {method === 'website' ? (
          <FormField
            name="url"
            label="Адрес страницы"
            type="url"
            required
            maxLength={2048}
            value={url}
            disabled={blocked}
            onChange={(event) => {
              setUrl(event.target.value);
              setResult(undefined);
              resolve.reset();
            }}
          />
        ) : (
          <>
            <PdfSelect
              files={files}
              value={pdf}
              required
              disabled={blocked}
              onChange={(path) => {
                setPdf(path);
                setResult(undefined);
                resolve.reset();
              }}
            />
            <label className="block space-y-1 text-sm font-medium">
              <span>Загрузить PDF в материалы</span>
              <input
                type="file"
                accept=".pdf,application/pdf"
                className="w-full text-sm"
                disabled={blocked}
                onChange={(event) => {
                  const file = event.currentTarget.files?.[0];
                  event.currentTarget.value = '';
                  if (!file) return;
                  setResult(undefined);
                  resolve.reset();
                  upload.mutate(
                    { files: [file], dir: 'materials' },
                    {
                      onSuccess(data) {
                        const uploaded = data.items.find((item) => item.mime === 'application/pdf');
                        if (uploaded) setPdf(uploaded.path);
                      },
                    },
                  );
                }}
              />
            </label>
            {upload.isPending && <LoadingState>Загружаем PDF…</LoadingState>}
          </>
        )}
        <Button type="submit" disabled={blocked}>
          {resolve.isPending ? 'Получаем данные…' : 'Предпросмотр'}
        </Button>
      </form>
      {resolve.isError && (
        <p role="alert" className="text-sm text-destructive">
          {vkrError(resolve.error)}
        </p>
      )}
      {result && (
        <div className="space-y-2 rounded-lg border p-3">
          <SourceSummary source={result.candidate} />
          <Button
            type="button"
            disabled={
              blocked ||
              (result.source.method === 'pdf' && result.source.version !== selectedFile?.version)
            }
            onClick={() => onSave({ kind: 'add', body: { source: result.source } })}
          >
            Добавить источник
          </Button>
        </div>
      )}
    </div>
  );
}
