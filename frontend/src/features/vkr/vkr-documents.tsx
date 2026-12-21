import { Button } from '@/components/ui/button';
import type { BuildDocument } from '@/features/pdf/pdf-queries';

const documentLabels: Record<BuildDocument, string> = {
  main: 'Записка',
  electronic: 'Электронная копия',
  slides: 'Презентация',
  handout: 'Раздатка',
};

export function VkrDocuments({
  value,
  documents,
  onChange,
}: {
  value: BuildDocument;
  documents: BuildDocument[];
  onChange: (document: BuildDocument) => void;
}) {
  return (
    <div role="group" aria-label="Документы ВКР" className="flex flex-wrap gap-1">
      {documents.map((document) => (
        <Button
          key={document}
          variant={value === document ? 'secondary' : 'ghost'}
          size="sm"
          aria-pressed={value === document}
          onClick={() => onChange(document)}
        >
          {documentLabels[document]}
        </Button>
      ))}
    </div>
  );
}
