import { usePdf } from './pdf-queries';
import { FileText } from 'lucide-react';
import { EmptyState, ErrorState, LoadingState } from '@/components/screen-state';
import { PdfViewer } from './pdf-viewer';
import type { PdfPosition } from './pdf-position';
import type { OpenFileAtLine } from '@/features/editor/editor-navigation';
import { useSynctexEdit, type SyncTexBox } from './synctex-queries';

export function PdfPanel({
  bid,
  position,
  openSource,
  highlights,
}: {
  bid?: string;
  position: PdfPosition;
  openSource: OpenFileAtLine;
  highlights?: SyncTexBox[];
}) {
  const pdf = usePdf(bid);
  const lookup = useSynctexEdit(bid, openSource);
  if (pdf.data || pdf.isError)
    return (
      <div className="flex h-full min-h-0 flex-col">
        {pdf.isError && (
          <ErrorState
            className="m-3 shrink-0"
            error={pdf.error}
            retry={() => void pdf.refetch()}
            retrying={pdf.isFetching}
            retryLabel="Повторить загрузку PDF"
            note={pdf.data ? 'Показан ранее загруженный PDF.' : undefined}
          />
        )}
        {pdf.data && (
          <div className="min-h-0 flex-1">
            <PdfViewer
              key={bid}
              blob={pdf.data.blob}
              position={position}
              onSourcePoint={lookup}
              highlights={highlights}
            />
          </div>
        )}
      </div>
    );
  if (bid && pdf.isPending) return <LoadingState className="p-4">Загружаем PDF…</LoadingState>;
  return (
    <EmptyState className="h-full" icon={FileText} title="PDF пока нет">
      Нажмите «Собрать PDF», чтобы увидеть документ.
    </EmptyState>
  );
}
