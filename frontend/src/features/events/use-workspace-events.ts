import { useState } from 'react';
import { useQueryClient, type QueryKey } from '@tanstack/react-query';
import type { components } from '@/api/schema';
import type { EventConnection } from '@/api/project-events';
import type { ProjectEvent } from '@/api/project-event';
import { sessionKey, useSession } from '@/features/auth/use-session';
import { useDraftStore } from '@/features/editor/draft-context';
import { planKey } from '@/features/plan/plan-data';
import { checksKey } from '@/features/checks/checks-query';
import { buildKeys } from '@/features/pdf/pdf-queries';
import { workspaceKeys } from '@/features/workspace/workspace-queries';
import type { FileChange } from '@/features/workspace/file-actions';
import { vkrOutlineKey } from '@/features/vkr/vkr-queries';
import { sourcesKey } from '@/features/vkr/sources/source-queries';
import { proposalKeys } from '@/features/vkr/proposals/proposal-queries';
import { usageKey } from '@/features/settings/usage-query';
import { useProjectEvents } from './use-project-events';

function pathIsMaterial(
  event: Extract<ProjectEvent, { event: 'file.changed' | 'file.deleted' | 'file.moved' }>,
) {
  const paths = event.event === 'file.moved' ? [event.data.from, event.data.to] : [event.data.path];
  return paths.some((path) => path === 'materials' || path.startsWith('materials/'));
}

export function useWorkspaceEvents(
  id: string,
  enabled: boolean,
  onChange: (change: FileChange, preserve: string[]) => void,
  chat?: { event: (event: ProjectEvent) => void; refresh: () => void },
) {
  const client = useQueryClient();
  const drafts = useDraftStore();
  const { data: session } = useSession();
  const [connection, setConnection] = useState<EventConnection>('connecting');
  const [failure, setFailure] = useState<string>();
  const current = () =>
    client.getQueryData<components['schemas']['MeResponse'] | null>(sessionKey)?.user.id ===
    session?.user.id;
  async function invalidate(queryKey: QueryKey, exact = false) {
    // Загрузкой текста редактора управляет DraftStore: её нельзя отменять чужим refresh.
    const filter = {
      queryKey,
      exact,
      predicate: (query: { queryKey: QueryKey }) => query.queryKey[4] !== 'editor',
    };
    void client.invalidateQueries({ ...filter, refetchType: 'none' });
    await client.cancelQueries(filter);
    if (current()) await client.invalidateQueries(filter);
  }
  const retry = useProjectEvents(id, enabled, {
    status(value, message) {
      setConnection(value);
      setFailure(message);
    },
    connected() {
      chat?.refresh();
      void invalidate(planKey(id), true);
      // Снимки закрывают разрыв, если события уже вытеснены из журнала Redis.
      void invalidate(workspaceKeys.tree(id), true);
      void invalidate(workspaceKeys.project(id), true);
      void invalidate(buildKeys.project(id));
      void invalidate(vkrOutlineKey(id), true);
      void invalidate(sourcesKey(id), true);
      void invalidate(proposalKeys.list(id));
      void invalidate(usageKey, true);
      for (const [, build] of client.getQueriesData<components['schemas']['BuildOut'] | null>({
        queryKey: buildKeys.project(id),
      })) {
        if (build) void invalidate(buildKeys.build(build.id), true);
      }
      for (const draft of drafts.all())
        if (draft.project === id) void drafts.refresh(id, draft.path);
    },
    event(event) {
      if (!current()) return;
      chat?.event(event);
      switch (event.event) {
        case 'project.locked':
          drafts.setProjectLock(id, event.data.run_id);
          break;
        case 'project.unlocked':
          if (drafts.projectLock(id)?.runId === event.data.run_id) drafts.setProjectLock(id, null);
          break;
        case 'file.changed':
          void drafts.refresh(id, event.data.path, event.data.version);
          void invalidate(workspaceKeys.file(id, event.data.path));
          void invalidate(workspaceKeys.tree(id), true);
          void invalidate(vkrOutlineKey(id), true);
          if (pathIsMaterial(event)) void invalidate(planKey(id), true);
          if (pathIsMaterial(event) || event.data.path === 'vkr/library.bib')
            void invalidate(sourcesKey(id), true);
          break;
        case 'file.deleted':
        case 'file.moved': {
          const change: FileChange =
            event.event === 'file.deleted'
              ? { kind: 'delete', path: event.data.path }
              : { kind: 'move', from: event.data.from, to: event.data.to };
          const path = change.kind === 'delete' ? change.path : change.from;
          const preserve = drafts
            .pending()
            .filter((draft) => draft.project === id)
            .map((draft) => draft.path);
          drafts.removedExternally(id, path);
          onChange(change, preserve);
          void invalidate(['projects', id, 'file']);
          void invalidate(workspaceKeys.tree(id), true);
          void invalidate(vkrOutlineKey(id), true);
          if (pathIsMaterial(event)) void invalidate(planKey(id), true);
          if (pathIsMaterial(event)) void invalidate(sourcesKey(id), true);
          break;
        }
        case 'build.started':
        case 'build.finished':
          if (event.event === 'build.finished') {
            const checks = client.getQueryData<components['schemas']['CheckResult']>(checksKey(id));
            if (checks?.pdf_checked === false && checks.build_id === event.data.build_id)
              void invalidate(checksKey(id), true);
          }
          void invalidate(buildKeys.latest(id, event.data.document), true);
          void invalidate(buildKeys.successful(id, event.data.document), true);
          void invalidate(buildKeys.build(event.data.build_id));
          break;
        case 'plan.updated':
          void invalidate(planKey(id), true);
          break;
        case 'vkr.proposal.updated':
          void invalidate(proposalKeys.list(id), true);
          void invalidate(proposalKeys.detail(id, event.data.proposal_id), true);
          break;
        case 'material.ready':
          void invalidate(planKey(id), true);
          void invalidate(sourcesKey(id), true);
          void invalidate(['projects', id, 'material-text', event.data.path]);
          void invalidate(usageKey, true);
          break;
        case 'run.finished':
          void invalidate(usageKey, true);
          break;
      }
    },
  });
  return { connection, retry, failure };
}
