import { useEffect, useMemo, useRef, useState, type FocusEvent, type SyntheticEvent } from 'react';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';
import type { ProjectFile } from '@/features/workspace/file-tree-data';
import type { EditorCursor, EditorTarget } from '../editor-navigation';
import {
  documentBounds,
  parseLatex,
  updateLatexPart,
  type LatexBlock,
  type TextPart,
} from './latex-blocks';
import type { InsertionAnchor } from './latex-insert';
import {
  escapeLatexText,
  lineAt,
  replaceLatexRange,
  sourceText,
  textOffsetInSource,
} from './latex-syntax';
import { StructurePreview } from './structure-preview';

const styleClasses = {
  plain: '',
  bold: 'font-semibold',
  italic: 'italic',
  underline: 'underline',
  monospace: 'font-mono',
};
const fieldClass =
  'min-w-0 rounded-md border border-transparent bg-transparent px-2 py-1 hover:border-border focus-visible:border-ring focus-visible:outline-none';

type Field = HTMLInputElement | HTMLTextAreaElement;

function anchorFor(blockAfter: number, part: TextPart, field: Field, raw: string): InsertionAnchor {
  const start = field.selectionStart ?? 0;
  const end = field.selectionEnd ?? start;
  return {
    blockAfter,
    inline: {
      from: part.from + textOffsetInSource(raw, start),
      to: part.from + textOffsetInSource(raw, end),
    },
    sample: field.value.slice(start, end),
  };
}

export function VisualEditor({
  id,
  files,
  path,
  value,
  readOnly,
  target,
  onChange,
  onCursor,
  onAnchor,
}: {
  id: string;
  files: ProjectFile[];
  path: string;
  value: string;
  readOnly: boolean;
  target?: EditorTarget;
  onChange: (value: string) => void;
  onCursor?: (cursor: EditorCursor) => void;
  onAnchor: (anchor: InsertionAnchor, source: string) => void;
}) {
  const [edited, setEdited] = useState<{ source: string; blocks: LatexBlock[] }>();
  const blocks = useMemo(
    () => (edited?.source === value ? edited.blocks : parseLatex(value)),
    [edited, value],
  );
  const root = useRef<HTMLDivElement>(null);
  const applied = useRef<EditorTarget>(undefined);
  const eol = value.includes('\r\n') ? '\r\n' : '\n';
  useEffect(() => {
    if (!target || target.path !== path || applied.current === target) return;
    const items = Array.from(
      root.current?.querySelectorAll<HTMLElement>('[data-visual-line]') ?? [],
    );
    const block =
      items.find((item) => Number(item.dataset.visualEnd) >= target.line) ?? items.at(-1);
    if (!block) return;
    applied.current = target;
    block.scrollIntoView?.({ block: 'nearest' });
    (block.querySelector<HTMLElement>('input, textarea, summary') ?? block).focus();
  }, [blocks, path, target]);

  function report(block: LatexBlock, part: TextPart, field: Field) {
    onAnchor(
      block.kind === 'paragraph' && part.style === 'plain'
        ? anchorFor(block.to, part, field, sourceText(value, part))
        : { blockAfter: block.to },
      value,
    );
    onCursor?.({
      path,
      line: lineAt(value, part.from) + lineAt(field.value, field.selectionStart ?? 0) - 1,
    });
  }
  function change(block: LatexBlock, part: TextPart, field: Field, multiline: boolean) {
    const normalized = multiline
      ? field.value.replace(/\r?\n/g, eol)
      : field.value.replace(/\s*[\r\n]+\s*/g, ' ');
    const escaped = escapeLatexText(normalized);
    const source = replaceLatexRange(value, part, escaped);
    const blockAfter = block.to + escaped.length - (part.to - part.from);
    onAnchor(
      block.kind === 'paragraph' && part.style === 'plain'
        ? anchorFor(blockAfter, part, field, escaped)
        : { blockAfter },
      source,
    );
    setEdited({ source, blocks: updateLatexPart(blocks, part, normalized, escaped.length) });
    onChange(source);
  }
  function appendParagraph() {
    const offset = documentBounds(value, blocks).to;
    const before = value.slice(0, offset);
    const separator =
      !before || /\r?\n[ \t]*\r?\n$/.test(before) ? '' : before.endsWith('\n') ? eol : eol + eol;
    onChange(
      replaceLatexRange(value, { from: offset, to: offset }, separator + 'Новый абзац' + eol),
    );
    onAnchor({}, value);
  }
  return (
    <div
      ref={root}
      aria-label="Визуальный редактор"
      className="h-full overflow-auto bg-card p-3 sm:p-4"
    >
      <div className="mx-auto max-w-3xl space-y-3">
        {blocks.map((block, index) => {
          const location = {
            'data-visual-line': lineAt(value, block.from),
            'data-visual-end': lineAt(value, block.to),
          };
          if (block.kind === 'heading') {
            const label =
              ['Глава', 'Раздел', 'Подраздел', 'Подзаголовок'][block.level] ?? 'Заголовок';
            return (
              <label key={index} {...location} className="block border-b pb-2">
                <span className="px-2 text-xs text-muted-foreground">{label}</span>
                <input
                  type="text"
                  aria-label={label}
                  className={cn(
                    fieldClass,
                    'w-full font-semibold',
                    block.level < 2 ? 'text-xl' : 'text-base',
                  )}
                  value={block.text.text}
                  readOnly={readOnly}
                  onFocus={(event) => report(block, block.text, event.currentTarget)}
                  onSelect={(event) => report(block, block.text, event.currentTarget)}
                  onChange={(event) => change(block, block.text, event.currentTarget, false)}
                />
              </label>
            );
          }
          if (block.kind === 'paragraph') {
            return (
              <div key={index} {...location} className="flex flex-wrap gap-1">
                {block.parts.map((part, partIndex) => {
                  const shared = {
                    'aria-label': 'Текст абзаца',
                    value: part.text,
                    readOnly,
                    onFocus: (event: FocusEvent<Field>) => report(block, part, event.currentTarget),
                    onSelect: (event: SyntheticEvent<Field>) =>
                      report(block, part, event.currentTarget),
                  };
                  if (block.parts.length === 1 || part.text.includes('\n')) {
                    return (
                      <textarea
                        key={partIndex}
                        {...shared}
                        rows={2}
                        className={cn(
                          fieldClass,
                          styleClasses[part.style],
                          'field-sizing-content min-h-12 w-full resize-y leading-relaxed',
                        )}
                        onChange={(event) => change(block, part, event.currentTarget, true)}
                      />
                    );
                  }
                  return (
                    <input
                      key={partIndex}
                      {...shared}
                      type="text"
                      className={cn(
                        fieldClass,
                        styleClasses[part.style],
                        'field-sizing-content max-w-full',
                      )}
                      onChange={(event) => change(block, part, event.currentTarget, false)}
                    />
                  );
                })}
              </div>
            );
          }
          const selectBlock = () => {
            onAnchor({ blockAfter: block.to }, value);
            onCursor?.({ path, line: location['data-visual-line'] });
          };
          if (
            block.kind !== 'latex' &&
            block.kind !== 'comment' &&
            block.kind !== 'document-start' &&
            block.kind !== 'document-end'
          )
            return (
              <div
                key={index}
                {...location}
                tabIndex={0}
                onFocus={selectBlock}
                className="rounded-lg border bg-secondary/30 p-3 focus-visible:outline-2 focus-visible:outline-ring"
              >
                <StructurePreview id={id} block={block} files={files} />
              </div>
            );
          return (
            <details
              key={index}
              {...location}
              className="rounded-lg border bg-secondary/40 px-3 py-2 text-sm"
            >
              <summary
                className="cursor-pointer break-words text-muted-foreground"
                onFocus={selectBlock}
              >
                {block.kind === 'comment' ? 'Комментарий LaTeX' : 'Фрагмент LaTeX'}
              </summary>
              <pre className="mt-2 overflow-auto text-xs">{sourceText(value, block)}</pre>
            </details>
          );
        })}
        <Button size="sm" variant="outline" disabled={readOnly} onClick={appendParagraph}>
          Добавить абзац
        </Button>
      </div>
    </div>
  );
}
