import { useEffect, useMemo, useRef, useState } from 'react';
import { Button } from '@/components/ui/button';
import { cn } from '@/lib/utils';
import type { EditorCursor, EditorTarget } from '../editor-navigation';
import { parseLatex, updateLatexPart, type LatexBlock, type TextPart } from './latex-blocks';
import { escapeLatexText, lineAt, replaceLatexRange, sourceText } from './latex-syntax';

const styleClasses = {
  plain: '',
  bold: 'font-semibold',
  italic: 'italic',
  underline: 'underline',
  monospace: 'font-mono',
};
const fieldClass =
  'min-w-0 rounded-md border border-transparent bg-transparent px-2 py-1 hover:border-border focus-visible:border-ring focus-visible:outline-none';

export function VisualEditor({
  path,
  value,
  readOnly,
  target,
  onChange,
  onCursor,
}: {
  path: string;
  value: string;
  readOnly: boolean;
  target?: EditorTarget;
  onChange: (value: string) => void;
  onCursor?: (cursor: EditorCursor) => void;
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

  function report(part: TextPart, text: string, offset: number) {
    onCursor?.({ path, line: lineAt(value, part.from) + lineAt(text, offset) - 1 });
  }
  function change(part: TextPart, text: string, multiline: boolean) {
    const normalized = multiline
      ? text.replace(/\r?\n/g, eol)
      : text.replace(/\s*[\r\n]+\s*/g, ' ');
    const escaped = escapeLatexText(normalized);
    const source = replaceLatexRange(value, part, escaped);
    setEdited({ source, blocks: updateLatexPart(blocks, part, normalized, escaped.length) });
    onChange(source);
  }
  function appendParagraph() {
    const separator =
      !value || /\r?\n[ \t]*\r?\n$/.test(value) ? '' : value.endsWith('\n') ? eol : eol + eol;
    onChange(value + separator + 'Новый абзац');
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
                  onFocus={(event) =>
                    report(
                      block.text,
                      event.currentTarget.value,
                      event.currentTarget.selectionStart ?? 0,
                    )
                  }
                  onSelect={(event) =>
                    report(
                      block.text,
                      event.currentTarget.value,
                      event.currentTarget.selectionStart ?? 0,
                    )
                  }
                  onChange={(event) => change(block.text, event.target.value, false)}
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
                    onFocus: (event: React.FocusEvent<HTMLInputElement | HTMLTextAreaElement>) =>
                      report(
                        part,
                        event.currentTarget.value,
                        event.currentTarget.selectionStart ?? 0,
                      ),
                    onSelect: (
                      event: React.SyntheticEvent<HTMLInputElement | HTMLTextAreaElement>,
                    ) =>
                      report(
                        part,
                        event.currentTarget.value,
                        event.currentTarget.selectionStart ?? 0,
                      ),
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
                        onChange={(event) => change(part, event.target.value, true)}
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
                      onChange={(event) => change(part, event.target.value, false)}
                    />
                  );
                })}
              </div>
            );
          }
          return (
            <details
              key={index}
              {...location}
              className="rounded-lg border bg-secondary/40 px-3 py-2 text-sm"
            >
              <summary
                className="cursor-pointer break-words text-muted-foreground"
                onFocus={() => onCursor?.({ path, line: location['data-visual-line'] })}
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
