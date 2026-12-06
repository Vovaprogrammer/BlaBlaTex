import type { components } from '@/api/schema';
import { ErrorState, LoadingState } from '@/components/screen-state';
import type { useVkrOutline } from './vkr-queries';

type Section = components['schemas']['OutlineSection'];

export function VkrOutline({
  query,
  selected,
  onSelect,
}: {
  query: ReturnType<typeof useVkrOutline>;
  selected?: string;
  onSelect: (section: Section, revision: string) => void;
}) {
  const outline = query.data;
  return (
    <nav aria-label="Оглавление ВКР" className="min-h-0 flex-1 space-y-3 overflow-auto p-3">
      {query.isError && (
        <ErrorState
          error={query.error}
          retry={() => void query.refetch()}
          retrying={query.isFetching}
        />
      )}
      {!outline && query.isPending && <LoadingState>Загружаем оглавление…</LoadingState>}
      {outline && (
        <>
          {outline.incomplete && (
            <p className="text-sm text-muted-foreground">Часть исходных файлов недоступна.</p>
          )}
          {outline.sections.length ? (
            <OutlineList
              sections={outline.sections}
              selected={selected}
              onSelect={(section) => onSelect(section, outline.source_revision)}
            />
          ) : (
            <p className="text-sm text-muted-foreground">В документе пока нет разделов.</p>
          )}
        </>
      )}
    </nav>
  );
}

function OutlineList({
  sections,
  selected,
  onSelect,
}: {
  sections: Section[];
  selected?: string;
  onSelect: (section: Section) => void;
}) {
  return (
    <ul className="space-y-1">
      {sections.map((section) => (
        <li key={section.section_id}>
          <button
            type="button"
            aria-current={section.section_id === selected ? 'location' : undefined}
            className="w-full rounded-md px-2 py-2 text-left text-sm break-words hover:bg-accent focus-visible:outline-2 focus-visible:outline-ring aria-[current=location]:bg-secondary aria-[current=location]:font-semibold"
            onClick={() => onSelect(section)}
          >
            {section.title}
          </button>
          {!!section.children?.length && (
            <div className="ml-2 border-l pl-1.5">
              <OutlineList sections={section.children} selected={selected} onSelect={onSelect} />
            </div>
          )}
        </li>
      ))}
    </ul>
  );
}
