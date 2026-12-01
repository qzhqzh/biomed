import { useEffect, useId, useMemo, useRef } from "react";

import { Button } from "@/components/ui/button";
import { Field, FieldLabel } from "@/components/ui/field";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type { Annotation, Excerpt } from "@/lib/passage-annotations";

function sentences(text: string): Excerpt[] {
  const segments = typeof Intl.Segmenter === "function"
    ? Array.from(new Intl.Segmenter("en", { granularity: "sentence" }).segment(text), part => part.segment)
    : text.split(/(?<=[.!?])(?=\s)/u);
  const result: Excerpt[] = [];
  let offset = 0;
  for (const part of segments) {
    const start = offset + Array.from(part.slice(0, part.length - part.trimStart().length)).length;
    const quote = part.trim();
    if (quote) result.push({ start, end: start + Array.from(quote).length, quote });
    offset += Array.from(part).length;
  }
  return result;
}

function readSelection(container: HTMLElement | null, text: string): Excerpt | null {
  const selection = window.getSelection();
  if (!container || !selection || selection.isCollapsed || selection.rangeCount !== 1) return null;
  const range = selection.getRangeAt(0);
  if (!container.contains(range.startContainer) || !container.contains(range.endContainer)) return null;
  const before = document.createRange();
  before.selectNodeContents(container);
  before.setEnd(range.startContainer, range.startOffset);
  // DOM offsets count UTF-16 units; Django validates Unicode code points.
  const prefix = before.toString();
  const quote = range.toString();
  if (!quote.trim() || text.slice(prefix.length, prefix.length + quote.length) !== quote) return null;
  const start = Array.from(prefix).length;
  return { start, end: start + Array.from(quote).length, quote };
}

export function HighlightedPassage({ text, active = [], selected = null, candidate = null }: {
  text: string; active?: Annotation[]; selected?: Excerpt | null; candidate?: Excerpt | null;
}) {
  const chars = Array.from(text);
  const saved = active.filter(item => item.start != null && item.end != null);
  const cuts = new Set([0, chars.length]);
  const highlight = selected ?? candidate;
  for (const range of [...saved, ...(highlight ? [highlight] : [])]) {
    cuts.add(range.start!);
    cuts.add(range.end!);
  }
  const positions = [...cuts].sort((a, b) => a - b);
  return positions.slice(1).map((end, i) => {
    const start = positions[i];
    const value = chars.slice(start, end).join("");
    if (selected && start >= selected.start && end <= selected.end)
      return <mark key={start} data-selected="true" className="bg-primary/20 text-foreground underline decoration-primary decoration-2 underline-offset-2">{value}</mark>;
    if (candidate && start >= candidate.start && end <= candidate.end)
      return <mark key={start} data-candidate="true" title="候选引文" className="bg-accent text-accent-foreground underline decoration-dashed underline-offset-2">{value}</mark>;
    if (saved.some(s => start >= s.start! && end <= s.end!))
      return <mark key={start} className="bg-secondary text-secondary-foreground">{value}</mark>;
    return value;
  });
}

export function AnnotationSource({ text, locator, annotations, selected, candidate, onSelect, editable }: {
  text: string; locator: string; annotations: Annotation[]; selected: Excerpt | null;
  candidate: Excerpt | null; onSelect: (span: Excerpt) => void; editable: boolean;
}) {
  const sourceRef = useRef<HTMLQuoteElement>(null);
  const selectId = useId();
  const choices = useMemo(() => sentences(text), [text]);
  useEffect(() => {
    sourceRef.current?.querySelector("mark[data-candidate]")?.scrollIntoView({ block: "nearest" });
  }, [candidate?.start, candidate?.end]);
  const index = choices.findIndex(span => span.start === selected?.start && span.end === selected?.end);
  const [selectionValue, selectionLabel] = selected && index < 0 ? ["custom", "当前手动选区"] : [index < 0 ? "" : String(index), ""];
  function useSelection() {
    const span = readSelection(sourceRef.current, text);
    if (span && editable) onSelect(span);
  }
  return <section aria-label="英文原段" className="flex min-w-0 flex-col gap-2">
    <h3 className="font-medium">英文原段</h3><p className="break-all text-xs text-muted-foreground">{locator}</p>
    <blockquote ref={sourceRef} lang="en" onPointerUp={useSelection} onKeyUp={useSelection}
      className="whitespace-pre-wrap break-words border-l-2 border-primary/40 pl-3 text-sm/relaxed">
      <HighlightedPassage text={text} active={annotations} selected={selected} candidate={candidate} />
    </blockquote>
    {candidate && <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
      <span>候选引文 · 字符 {candidate.start}–{candidate.end}</span>
      {editable && <Button type="button" variant="outline" size="sm" onClick={() => onSelect(candidate)}>选用候选引文</Button>}
    </div>}
    {editable && <Field>
      <FieldLabel htmlFor={selectId}>选择英文核心句</FieldLabel>
      <Select value={selectionValue} onValueChange={value => { if (choices[Number(value)]) onSelect(choices[Number(value)]); }}>
        <SelectTrigger id={selectId} className="w-full min-w-0"><SelectValue placeholder="按句选择，也可直接在原文中划选" /></SelectTrigger>
        <SelectContent><SelectGroup>
          {selectionValue === "custom" && <SelectItem value="custom" disabled>{selectionLabel}</SelectItem>}
          {choices.map((span, n) => <SelectItem key={span.start} value={String(n)}><span className="line-clamp-2 whitespace-normal">{n + 1}. {span.quote}</span></SelectItem>)}
        </SelectGroup></SelectContent>
      </Select>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="button" size="sm" variant="link" onMouseDown={event => event.preventDefault()} onClick={useSelection}>采用原文选区</Button>
        {selected && <span className="text-xs text-muted-foreground">已选字符 {selected.start}–{selected.end}</span>}
      </div>
    </Field>}
  </section>;
}
