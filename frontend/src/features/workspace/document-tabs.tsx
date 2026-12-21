import { lazy, Suspense, useCallback, useEffect, useRef, type ReactNode } from 'react';
import { FileText, X } from 'lucide-react';
import { useIsMutating } from '@tanstack/react-query';
import { fileName, type ProjectFile } from './file-tree-data';
import { useProjectTree } from './workspace-queries';
import type { TabAction, WorkspaceTabs } from './workspace-tabs';
import { useDraftRevision, useDraftStore } from '@/features/editor/draft-context';
import type { EditorCursor, EditorTarget } from '@/features/editor/editor-navigation';
const FileEditor = lazy(() =>
  import('@/features/editor/file-editor').then((module) => ({ default: module.FileEditor })),
);
const MaterialPreview = lazy(() =>
  import('@/features/materials/material-preview').then((module) => ({
    default: module.MaterialPreview,
  })),
);
const BinaryPreview = lazy(() =>
  import('@/features/materials/binary-preview').then((module) => ({
    default: module.BinaryPreview,
  })),
);

function tabId(path: string | null) {
  return path === null ? 'document-pdf-tab' : `document-file-${encodeURIComponent(path)}`;
}
export function DocumentTabs({
  id,
  state,
  dispatch,
  pdf,
  tools,
  visualLatex = false,
}: {
  id: string;
  state: WorkspaceTabs;
  dispatch: (action: TabAction) => void;
  pdf: ReactNode;
  tools?: ReactNode;
  visualLatex?: boolean;
}) {
  const tree = useProjectTree(id);
  const drafts = useDraftStore();
  const draftRevision = useDraftRevision();
  const changing = useIsMutating({ mutationKey: ['projects', id, 'files'] });
  const tabs = useRef<HTMLDivElement>(null);
  const reportCursor = useCallback(
    (cursor: EditorCursor) => dispatch({ kind: 'cursor', cursor }),
    [dispatch],
  );
  useEffect(() => {
    if (tree.data && !changing && !tree.isFetching && !tree.isStale)
      dispatch({
        kind: 'prune',
        paths: [
          ...tree.data.items.filter((item) => item.kind !== 'folder').map((item) => item.path),
          ...drafts
            .pending()
            .filter((draft) => draft.project === id)
            .map((draft) => draft.path),
        ],
      });
  }, [tree.data, tree.isFetching, tree.isStale, dispatch, changing, drafts, id, draftRevision]);
  const selected =
    state.active === null ? undefined : tree.data?.items.find((item) => item.path === state.active);
  function close(path: string) {
    dispatch({ kind: 'close', path });
    window.setTimeout(
      () => tabs.current?.querySelector<HTMLButtonElement>('[aria-selected=true]')?.focus(),
      0,
    );
  }
  return (
    <section aria-label="Документ и файлы" className="flex h-full min-h-0 flex-col">
      <div
        ref={tabs}
        role="tablist"
        aria-label="Открытые документы"
        className="flex min-h-14 shrink-0 overflow-x-auto border-b px-2"
        onKeyDown={(event) => {
          if (!(event.target instanceof HTMLElement) || event.target.getAttribute('role') !== 'tab')
            return;
          const paths = [null, ...state.paths];
          const index = paths.indexOf(state.active);
          let next: number;
          if (event.key === 'ArrowRight') next = (index + 1) % paths.length;
          else if (event.key === 'ArrowLeft') next = (index - 1 + paths.length) % paths.length;
          else if (event.key === 'Home') next = 0;
          else if (event.key === 'End') next = paths.length - 1;
          else if (event.key === 'Delete' && state.active !== null) {
            event.preventDefault();
            close(state.active);
            return;
          } else return;
          event.preventDefault();
          const path = paths[next] ?? null;
          dispatch({ kind: 'select', path });
          document.getElementById(tabId(path))?.focus();
        }}
      >
        {[null, ...state.paths].map((path) => (
          <div
            key={path ?? '__pdf'}
            className={`flex shrink-0 items-center gap-1 border-b-2 ${state.active === path ? 'border-ring bg-secondary' : 'border-transparent'}`}
          >
            <button
              type="button"
              role="tab"
              id={tabId(path)}
              aria-selected={state.active === path}
              aria-controls="document-panel"
              tabIndex={state.active === path ? 0 : -1}
              onClick={() => dispatch({ kind: 'select', path })}
              className="flex min-h-12 max-w-52 items-center gap-2 rounded px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
              title={path ?? 'Предпросмотр PDF'}
            >
              <FileText className="size-4 shrink-0 text-ring" aria-hidden="true" />
              <span className="truncate">{path === null ? 'PDF' : fileName(path)}</span>
            </button>
            {path !== null && (
              <button
                type="button"
                aria-label={`Закрыть ${path}`}
                onClick={() => close(path)}
                className="mr-1 flex size-7 items-center justify-center rounded outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
              >
                <X className="size-3" aria-hidden="true" />
              </button>
            )}
          </div>
        ))}
      </div>
      {tools}
      <div
        role="tabpanel"
        id="document-panel"
        aria-labelledby={tabId(state.active)}
        className="min-h-0 flex-1 overflow-hidden"
      >
        {state.active === null ? (
          pdf
        ) : selected ? (
          <FilePreview
            key={selected.path}
            id={id}
            file={selected}
            files={tree.data?.items ?? []}
            target={state.target}
            onCursor={reportCursor}
            visualLatex={visualLatex}
          />
        ) : drafts.get(id, state.active) ? (
          <Suspense
            fallback={
              <p role="status" className="p-4">
                Открываем черновик…
              </p>
            }
          >
            <FileEditor id={id} path={state.active} target={state.target} onCursor={reportCursor} />
          </Suspense>
        ) : (
          <p role="status" className="p-4">
            Обновляем сведения о файле…
          </p>
        )}
      </div>
    </section>
  );
}

function FilePreview({
  id,
  file,
  files,
  target,
  onCursor,
  visualLatex,
}: {
  id: string;
  file: ProjectFile;
  files: ProjectFile[];
  target?: EditorTarget;
  onCursor: (cursor: EditorCursor) => void;
  visualLatex: boolean;
}) {
  if (file.role === 'material')
    return (
      <Suspense
        fallback={
          <p role="status" className="p-4">
            Открываем материал…
          </p>
        }
      >
        <MaterialPreview id={id} file={file} target={target} onCursor={onCursor} />
      </Suspense>
    );
  return file.kind === 'text' ? (
    <Suspense
      fallback={
        <p role="status" className="p-4">
          Открываем редактор…
        </p>
      }
    >
      <FileEditor
        id={id}
        path={file.path}
        readOnly={file.role === 'generated'}
        visual={visualLatex && file.role === 'source' && /\.tex$/i.test(file.path)}
        files={files}
        version={file.version}
        target={target}
        onCursor={file.role === 'generated' ? undefined : onCursor}
      />
    </Suspense>
  ) : (
    <Suspense
      fallback={
        <p role="status" className="p-4">
          Открываем файл…
        </p>
      }
    >
      <BinaryPreview key={file.version} id={id} file={file} />
    </Suspense>
  );
}
