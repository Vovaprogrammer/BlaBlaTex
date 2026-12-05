import { withinPath } from './file-tree-data';
import type { FileChange } from './file-actions';
import type { EditorCursor, EditorTarget } from '@/features/editor/editor-navigation';

export type WorkspaceTabs = {
  paths: string[];
  active: string | null;
  target?: EditorTarget;
  cursor?: EditorCursor;
};
export const initialTabs: WorkspaceTabs = { paths: [], active: null };
export type TabAction =
  | { kind: 'open'; path: string; line?: number }
  | { kind: 'cursor'; cursor: EditorCursor }
  | { kind: 'select'; path: string | null }
  | { kind: 'close'; path: string }
  | { kind: 'change'; change: FileChange; preserve?: string[] }
  | { kind: 'prune'; paths: string[] };
export function tabsReducer(state: WorkspaceTabs, action: TabAction): WorkspaceTabs {
  switch (action.kind) {
    case 'cursor':
      return state.active === action.cursor.path && state.cursor?.line !== action.cursor.line
        ? { ...state, cursor: action.cursor }
        : state;
    case 'open':
      return {
        ...state,
        paths: state.paths.includes(action.path) ? state.paths : [...state.paths, action.path],
        active: action.path,
        cursor: state.cursor?.path === action.path ? state.cursor : undefined,
        ...(action.line !== undefined && Number.isSafeInteger(action.line) && action.line > 0
          ? {
              target: {
                path: action.path,
                line: action.line,
                sequence: (state.target?.sequence ?? 0) + 1,
              },
            }
          : {}),
      };
    case 'select': {
      const active =
        action.path === null || state.paths.includes(action.path) ? action.path : state.active;
      return {
        ...state,
        active,
        cursor: active === null || active === state.cursor?.path ? state.cursor : undefined,
      };
    }
    case 'close': {
      const index = state.paths.indexOf(action.path);
      const paths = state.paths.filter((path) => path !== action.path);
      return {
        paths,
        active:
          state.active !== action.path ? state.active : (paths[index] ?? paths.at(-1) ?? null),
        cursor: state.cursor?.path === action.path ? undefined : state.cursor,
      };
    }
    case 'change': {
      const change = action.change;
      if (change.kind === 'create')
        return change.folder ? state : tabsReducer(state, { kind: 'open', path: change.path });
      if (change.kind === 'move') {
        const move = (path: string) =>
          withinPath(path, change.from) && !action.preserve?.includes(path)
            ? change.to + path.slice(change.from.length)
            : path;
        return {
          ...state,
          paths: [...new Set(state.paths.map(move))],
          active: state.active === null ? null : move(state.active),
          cursor:
            state.cursor && move(state.cursor.path) === state.cursor.path
              ? state.cursor
              : undefined,
          ...(state.target ? { target: { ...state.target, path: move(state.target.path) } } : {}),
        };
      }
      const paths = state.paths.filter(
        (path) => !withinPath(path, change.path) || action.preserve?.includes(path),
      );
      return {
        paths,
        active: state.active !== null && paths.includes(state.active) ? state.active : null,
        cursor: state.cursor && paths.includes(state.cursor.path) ? state.cursor : undefined,
      };
    }
    case 'prune': {
      const paths = state.paths.filter((path) => action.paths.includes(path));
      if (paths.length === state.paths.length) return state;
      return {
        paths,
        active: state.active !== null && paths.includes(state.active) ? state.active : null,
        cursor: state.cursor && paths.includes(state.cursor.path) ? state.cursor : undefined,
      };
    }
  }
}
