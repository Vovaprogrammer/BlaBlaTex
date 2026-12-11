import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ApiError } from '@/api/api-error';
import { api } from '@/api/client';
import type { components } from '@/api/schema';
import { sessionKey, useSession } from '@/features/auth/use-session';
import { useDraftStore } from '@/features/editor/draft-context';
import { workspaceKeys } from '@/features/workspace/workspace-queries';
import { fetchVkrOutline, vkrOutlineKey } from '../vkr-queries';

type Schemas = components['schemas'];
export type Proposal = Schemas['VkrProposal'];
export type Hunk = Schemas['VkrProposalHunk'];
export type ProposalInfo = Schemas['VkrProposalInfo'];
export type ProposalSection = Schemas['OutlineSection'];
export type ProposalRequest = { text: string; section?: ProposalSection };
type Decision = Schemas['VkrProposalHunkDecision']['decision'];
const base = '/api/v1/projects/{pid}/vkr/proposals';
const detail = '/api/v1/projects/{pid}/vkr/proposals/{proposal_id}';

export function proposalSections(sections: ProposalSection[]): ProposalSection[] {
  return sections.flatMap((section) => [section, ...proposalSections(section.children ?? [])]);
}

export function currentProposalSection(sections: ProposalSection[], original: ProposalSection) {
  const same = sections.find((section) => section.section_id === original.section_id);
  if (same) return same;
  const matches = sections.filter(
    (section) =>
      section.title === original.title &&
      section.kind === original.kind &&
      section.heading.path === original.heading.path,
  );
  return matches.length === 1 ? matches[0] : undefined;
}

export const proposalKeys = {
  list: (id: string) => ['projects', id, 'vkr', 'proposals'] as const,
  detail: (id: string, proposalId: string) => [...proposalKeys.list(id), proposalId] as const,
};

function dataOrThrow<T>(data: T | undefined): T {
  if (!data)
    throw new ApiError(0, 'invalid_response', 'Сервер не подтвердил операцию с предложением.');
  return data;
}

export const proposalRunning = (status?: ProposalInfo['status']) =>
  status === 'queued' || status === 'running';

export function useProposals(pid: string, enabled: boolean) {
  return useInfiniteQuery({
    queryKey: proposalKeys.list(pid),
    enabled,
    initialPageParam: undefined as string | undefined,
    queryFn: async ({ signal, pageParam }) =>
      dataOrThrow(
        (
          await api.GET(base, {
            params: { path: { pid }, query: { before: pageParam } },
            signal,
          })
        ).data,
      ),
    getNextPageParam: (last) => (last.has_more ? last.items.at(-1)?.id : undefined),
    refetchInterval: (query) =>
      query.state.data?.pages.some((page) =>
        page.items.some((item) => proposalRunning(item.status)),
      )
        ? 5000
        : false,
  });
}

export function useProposal(pid: string, proposal_id?: string) {
  return useQuery({
    queryKey: proposalKeys.detail(pid, proposal_id ?? ''),
    enabled: Boolean(proposal_id),
    queryFn: async ({ signal }) =>
      dataOrThrow(
        (
          await api.GET(detail, {
            params: { path: { pid, proposal_id: proposal_id! } },
            signal,
          })
        ).data,
      ),
    refetchInterval: (query) => (proposalRunning(query.state.data?.status) ? 3000 : false),
  });
}

export function useProposalPdf(pid: string, proposal_id: string) {
  return useQuery({
    queryKey: [...proposalKeys.detail(pid, proposal_id), 'preview'],
    staleTime: Infinity,
    queryFn: async ({ signal }) =>
      dataOrThrow(
        (
          await api.GET('/api/v1/projects/{pid}/vkr/proposals/{proposal_id}/preview', {
            params: { path: { pid, proposal_id } },
            parseAs: 'blob',
            signal,
          })
        ).data,
      ),
  });
}

export function useProposalActions(pid: string) {
  const client = useQueryClient();
  const drafts = useDraftStore();
  const { data: session } = useSession();
  const owner = session?.user.id;
  const meta = { inlineErrors: true, sessionUserId: owner };
  const current = () =>
    Boolean(owner) &&
    client.getQueryData<Schemas['MeResponse'] | null>(sessionKey)?.user.id === owner;
  function checkSession() {
    if (!current()) throw new ApiError(0, 'session_changed', 'Сессия изменилась. Войдите заново.');
  }
  const submit = useMutation({
    meta,
    mutationFn: async ({ text, section }: ProposalRequest) => {
      await drafts.flush(pid);
      checkSession();
      let section_id: string | undefined;
      if (section) {
        const outline = await client.fetchQuery({
          queryKey: vkrOutlineKey(pid),
          staleTime: 0,
          queryFn: ({ signal }) => fetchVkrOutline(pid, signal),
        });
        section_id = currentProposalSection(
          proposalSections(outline.sections),
          section,
        )?.section_id;
        if (!section_id)
          throw new ApiError(0, 'invalid_section', 'Раздел изменился. Выберите его заново.');
      }
      checkSession();
      return dataOrThrow(
        (
          await api.POST(base, {
            params: { path: { pid } },
            body: { text, section_id },
          })
        ).data,
      );
    },
    onSuccess() {
      if (current())
        void client.invalidateQueries({ queryKey: proposalKeys.list(pid), exact: true });
    },
  });
  const decide = useMutation({
    meta,
    mutationFn: async ({
      proposalId,
      hunk,
      decision,
    }: {
      proposalId: string;
      hunk: Hunk;
      decision: Decision;
    }) => {
      if (decision === 'accept') await drafts.flush(pid, hunk.path);
      checkSession();
      return dataOrThrow(
        (
          await api.PUT('/api/v1/projects/{pid}/vkr/proposals/{proposal_id}/hunks/{hunk_id}', {
            params: { path: { pid, proposal_id: proposalId, hunk_id: hunk.id } },
            body: { decision },
          })
        ).data,
      );
    },
    async onSuccess(result, { proposalId, decision }) {
      if (!current()) return;
      const key = proposalKeys.detail(pid, proposalId);
      client.setQueryData<Proposal>(
        key,
        (previous) =>
          previous && {
            ...previous,
            hunks: previous.hunks.map((hunk) => (hunk.id === result.id ? result : hunk)),
          },
      );
      await Promise.all([
        client.invalidateQueries({ queryKey: key, exact: true }),
        ...(decision === 'accept'
          ? [
              drafts.refresh(pid, result.path),
              client.invalidateQueries({ queryKey: workspaceKeys.tree(pid), exact: true }),
              client.invalidateQueries({
                queryKey: workspaceKeys.file(pid, result.path),
                predicate: (query) => query.queryKey[4] !== 'editor',
              }),
            ]
          : []),
      ]);
    },
    async onError(error, { proposalId }) {
      if (current() && error instanceof ApiError && error.status === 409)
        await client.invalidateQueries({
          queryKey: proposalKeys.detail(pid, proposalId),
          exact: true,
        });
    },
  });
  return { submit, decide };
}
