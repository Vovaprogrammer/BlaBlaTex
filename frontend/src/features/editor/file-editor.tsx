import { lazy, Suspense, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { LockKeyhole } from 'lucide-react';
import type { EditorView } from '@codemirror/view';
import { Button } from '@/components/ui/button';
import { useDraftStore, useProjectLock } from './draft-context';
import { SourceEditor } from './source-editor';
import { ConflictDialog } from './conflict-dialog';
import type { EditorCursor, EditorTarget } from './editor-navigation';
import type { ProjectFile } from '@/features/workspace/file-tree-data';
import { LatexToolbar } from './visual/latex-toolbar';
import { parseLatex } from './visual/latex-blocks';
import { lineAt, plainLatexText, sourceText } from './visual/latex-syntax';
import type { InsertionAnchor } from './visual/latex-insert';
const VisualEditor = lazy(() =>
  import('./visual/visual-editor').then((module) => ({ default: module.VisualEditor })),
);

const statuses = {
  loading: 'Загружаем файл…',
  saved: 'Все изменения сохранены',
  dirty: 'Есть несохранённые изменения',
  saving: 'Сохраняем…',
  error: 'Изменения не сохранены',
  conflict: 'Файл изменился на сервере',
  locked: 'Редактирование временно недоступно',
  missing: 'Файл недоступен. Ваш текст остался в черновике',
};
export function FileEditor({
  id,
  path,
  readOnly = false,
  version,
  target,
  onCursor,
  visual = false,
  files = [],
}: {
  id: string;
  path: string;
  readOnly?: boolean;
  version?: number;
  target?: EditorTarget;
  onCursor?: (cursor: EditorCursor) => void;
  visual?: boolean;
  files?: ProjectFile[];
}) {
  const store = useDraftStore();
  const draft = useSyncExternalStore(store.subscribe, () => store.get(id, path));
  const locked = Boolean(useProjectLock(id));
  const [copyMessage, setCopyMessage] = useState('');
  const [visualMode, setVisualMode] = useState(false);
  const cursor = useRef<EditorCursor>(undefined);
  const sourceView = useRef<EditorView>(undefined);
  const visualAnchor = useRef<{ anchor: InsertionAnchor; source: string }>(undefined);
  const [returnTo, setReturnTo] = useState<{ previous?: EditorTarget; next: EditorTarget }>();
  const editorTarget = returnTo && returnTo.previous === target ? returnTo.next : target;
  const editorReadOnly =
    readOnly ||
    locked ||
    !draft?.etag ||
    ['loading', 'locked', 'missing', 'conflict'].includes(draft.status);
  function reportCursor(position: EditorCursor) {
    cursor.current = position;
    onCursor?.(position);
  }
  function changeMode(value: boolean) {
    if (visualMode === value) return;
    const last = cursor.current;
    if (last)
      setReturnTo({
        previous: target,
        next: { ...last, sequence: (editorTarget?.sequence ?? 0) + 1 },
      });
    setVisualMode(value);
  }
  function getAnchor(): InsertionAnchor {
    if (!draft) return {};
    if (visualMode)
      return visualAnchor.current?.source === draft.text ? visualAnchor.current.anchor : {};
    const view = sourceView.current;
    if (!view || view.state.doc.toString() !== draft.text.replace(/\r\n/g, '\n')) return {};
    const doc = view.state.doc;
    const rawLines = draft.text.split('\n');
    function rawOffset(offset: number) {
      const line = doc.lineAt(offset);
      return (
        rawLines.slice(0, line.number - 1).reduce((total, text) => total + text.length + 1, 0) +
        offset -
        line.from
      );
    }
    const { from, to } = view.state.selection.main;
    const selected = { from: rawOffset(from), to: rawOffset(to) };
    const block = parseLatex(draft.text).find(
      (item) => item.from <= selected.from && item.to >= selected.from,
    );
    if (block?.kind === 'paragraph') {
      const part = block.parts.find(
        (part) => part.style === 'plain' && part.from <= selected.from && part.to >= selected.to,
      );
      if (
        part &&
        plainLatexText(draft.text.slice(part.from, selected.from)) !== undefined &&
        plainLatexText(draft.text.slice(selected.to, part.to)) !== undefined
      ) {
        const sample = plainLatexText(sourceText(draft.text, selected));
        if (sample !== undefined) return { blockAfter: block.to, inline: selected, sample };
      }
    }
    return { blockAfter: block?.to };
  }
  useEffect(() => {
    store.open(id, path, readOnly);
  }, [store, id, path, readOnly]);
  useEffect(() => {
    if (version !== undefined) store.open(id, path, readOnly, version);
  }, [store, id, path, readOnly, version]);
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="space-y-2 border-b p-3">
        <p className="break-words text-sm font-semibold">{path}</p>
        {visual && !readOnly && (
          <div role="group" aria-label="Режим редактора" className="flex flex-wrap gap-1">
            <Button
              size="sm"
              variant={visualMode ? 'secondary' : 'ghost'}
              aria-pressed={visualMode}
              onClick={() => changeMode(true)}
            >
              Визуальный
            </Button>
            <Button
              size="sm"
              variant={visualMode ? 'ghost' : 'secondary'}
              aria-pressed={!visualMode}
              onClick={() => changeMode(false)}
            >
              LaTeX
            </Button>
            {draft && (
              <LatexToolbar
                projectId={id}
                value={draft.text}
                files={files}
                disabled={editorReadOnly}
                getAnchor={getAnchor}
                onApply={(source, offset) => {
                  store.edit(id, path, source);
                  visualAnchor.current = undefined;
                  setReturnTo({
                    previous: target,
                    next: {
                      path,
                      line: lineAt(source, offset),
                      sequence: (editorTarget?.sequence ?? 0) + 1,
                    },
                  });
                }}
              />
            )}
          </div>
        )}
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          {readOnly ? (
            <span className="flex items-center gap-2">
              <LockKeyhole className="size-4" aria-hidden="true" />
              Создаётся автоматически, только чтение
            </span>
          ) : (
            <span role="status">{draft ? statuses[draft.status] : 'Загружаем файл…'}</span>
          )}
          {!locked && draft && ['error', 'locked', 'missing'].includes(draft.status) && (
            <Button size="sm" variant="outline" onClick={() => store.retry(id, path)}>
              Повторить
            </Button>
          )}
          {!locked && draft?.backup !== undefined && (
            <Button size="sm" variant="outline" onClick={() => store.restore(id, path)}>
              Вернуть мой черновик
            </Button>
          )}
          {!locked && draft?.status === 'conflict' && <ConflictDialog draft={draft} />}
        </div>
        {draft?.error && (
          <p role="alert" className="text-sm text-destructive">
            {draft.error}
          </p>
        )}
        {draft &&
          ['error', 'locked', 'missing', 'conflict'].includes(draft.status) &&
          draft.etag && (
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                if (!navigator.clipboard) {
                  setCopyMessage('Выделите текст в редакторе и скопируйте вручную.');
                  return;
                }
                void navigator.clipboard
                  .writeText(draft.text)
                  .then(() => setCopyMessage('Текст скопирован'))
                  .catch(() =>
                    setCopyMessage(
                      'Не удалось скопировать. Выделите текст в редакторе и скопируйте вручную.',
                    ),
                  );
              }}
            >
              Скопировать мой текст
            </Button>
          )}
        {copyMessage && (
          <p role="status" className="text-sm">
            {copyMessage}
          </p>
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-hidden">
        {!draft || (draft.status === 'loading' && !draft.etag) ? (
          <p role="status" className="p-4">
            Загружаем файл…
          </p>
        ) : visual && visualMode ? (
          <Suspense
            fallback={
              <p role="status" className="p-4">
                Открываем визуальный редактор…
              </p>
            }
          >
            <VisualEditor
              id={id}
              files={files}
              path={path}
              value={draft.text}
              readOnly={editorReadOnly}
              target={editorTarget}
              onCursor={reportCursor}
              onAnchor={(anchor, source) => {
                visualAnchor.current = { anchor, source };
              }}
              onChange={(text) => store.edit(id, path, text)}
            />
          </Suspense>
        ) : (
          <SourceEditor
            target={editorTarget}
            onCreate={
              visual
                ? (view) => {
                    sourceView.current = view;
                  }
                : undefined
            }
            onCursor={visual ? reportCursor : onCursor}
            path={path}
            value={draft.text}
            readOnly={editorReadOnly}
            onChange={(text) => store.edit(id, path, text)}
          />
        )}
      </div>
    </div>
  );
}
