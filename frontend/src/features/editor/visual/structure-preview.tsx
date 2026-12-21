import { useEffect, useMemo, useState } from 'react';
import { renderToString } from 'katex';
import 'katex/dist/katex.min.css';
import { useProjectBlob } from '@/features/materials/material-queries';
import type { ProjectFile } from '@/features/workspace/file-tree-data';
import type { LatexStructure } from './latex-structures';

export function StructurePreview({
  id,
  block,
  files,
}: {
  id: string;
  block: LatexStructure;
  files: ProjectFile[];
}) {
  switch (block.kind) {
    case 'math':
      return <Formula expression={block.expression} display={block.display} />;
    case 'reference':
      return (
        <p className="text-sm break-all text-ring">
          {/cite$/.test(block.command) ? 'Источник' : 'Ссылка'} [{block.text}
          {block.pages ? ', ' + block.pages : ''}]
        </p>
      );
    case 'quote':
      return (
        <blockquote className="border-l-2 border-ring pl-3 whitespace-pre-wrap">
          {block.text}
        </blockquote>
      );
    case 'list': {
      const List = block.numbered ? 'ol' : 'ul';
      return (
        <List className={block.numbered ? 'list-decimal pl-6' : 'list-disc pl-6'}>
          {block.items.map((item, index) => (
            <li key={index}>{item}</li>
          ))}
        </List>
      );
    }
    case 'table':
      return (
        <div className="overflow-auto">
          <table className="w-full border-collapse text-sm">
            <caption className="mb-2 text-left font-medium">{block.caption}</caption>
            <tbody>
              {block.rows.map((row, index) => (
                <tr key={index}>
                  {row.map((cell, column) => (
                    <td className="border p-2" key={column}>
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case 'figure': {
      const file = files.find((item) => item.path === block.path);
      return (
        <figure className="space-y-2">
          {file && (file.mime === 'image/png' || file.mime === 'image/jpeg') ? (
            <Picture id={id} file={file} title={block.caption} />
          ) : (
            <p className="text-sm break-all text-muted-foreground">{block.path}</p>
          )}
          <figcaption className="text-sm font-medium">{block.caption}</figcaption>
        </figure>
      );
    }
  }
}

function Picture({ id, file, title }: { id: string; file: ProjectFile; title: string }) {
  const { data, isError } = useProjectBlob(id, file);
  const [url, setUrl] = useState<{ blob: Blob; src: string }>();
  const [failed, setFailed] = useState<string>();
  useEffect(() => {
    if (!data) return;
    const src = URL.createObjectURL(data);
    // URL изображения связан с конкретной версией файла.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setUrl({ blob: data, src });
    return () => URL.revokeObjectURL(src);
  }, [data]);
  if (isError || (failed && failed === url?.src))
    return <p className="text-sm text-muted-foreground">Не удалось загрузить рисунок.</p>;
  return url && url.blob === data ? (
    <img
      src={url.src}
      alt={title || file.path}
      loading="lazy"
      onError={() => setFailed(url.src)}
      className="max-h-48 max-w-full object-contain"
    />
  ) : (
    <p className="text-sm text-muted-foreground">Загружаем рисунок…</p>
  );
}

export function Formula({ expression, display }: { expression: string; display: boolean }) {
  const html = useMemo(() => {
    if (expression.length > 4000) return;
    try {
      return renderToString(expression, {
        displayMode: display,
        output: 'htmlAndMathml',
        strict: 'ignore',
        throwOnError: true,
        trust: false,
        maxExpand: 128,
        maxSize: 8,
      });
    } catch {
      return undefined;
    }
  }, [display, expression]);
  return html ? (
    <div
      aria-label="Формула"
      className="overflow-auto"
      dangerouslySetInnerHTML={{ __html: html }}
    />
  ) : (
    <code className="text-sm break-all whitespace-pre-wrap">{expression}</code>
  );
}
