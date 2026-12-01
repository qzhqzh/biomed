import { useState } from "react";
import { PassageAnnotation } from "@/components/knowledge/PassageAnnotation";
import { ErrorMessage } from "@/components/curation/Common";
import { Button } from "@/components/ui/button";
import { useCuration } from "@/lib/curation";

type ReviewedPassages = {
  count: number;
  results: {
    passage: { id: string; locator: string };
    sentences: { start: number; end: number }[];
    findings: { annotation_id: string; kind: string; statement: string }[];
    coverage: { annotation_id: string }[];
  }[];
};

const PAGE_SIZE = 10;

export function ArticleReviewPassages({ versionId }: { versionId: string }) {
  const [open, setOpen] = useState(false);
  const [offset, setOffset] = useState(0);
  const path = `knowledge/versions/${versionId}/references/`;
  const review = useCuration<ReviewedPassages>(open ? `${path}?limit=${PAGE_SIZE}&offset=${offset}` : null);
  return <details onToggle={event => setOpen(event.currentTarget.open)} className="rounded-md border p-3">
    <summary className="cursor-pointer font-medium">已核段落与人工补录</summary>
    {open && <div className="mt-3 flex flex-col gap-3">
      <ErrorMessage error={review.error} />
      {review.loading && <p>正在读取核读记录…</p>}
      {review.data && <>
        {review.data.count === 0 && <p>此资料版本尚无人工核读记录。</p>}
        <ul className="divide-y">{review.data.results.map(item => <li key={item.passage.id} className="flex flex-col items-start gap-2 py-2">
          <span className="break-all text-xs text-muted-foreground">{item.passage.locator}</span>
          {item.findings.filter(f => f.kind === "missed_finding").map(f =>
            <p className="break-words" key={f.annotation_id}>人工补录　{f.statement}</p>)}
          {!item.sentences.length && !item.coverage.length && <p>本段仅有历史记录。</p>}
          <PassageAnnotation passageId={item.passage.id} title={item.passage.locator} onClose={review.refresh} />
        </li>)}</ul>
        {review.data.count > PAGE_SIZE && <div className="flex gap-3">
          <Button type="button" variant="outline" size="sm" disabled={!offset} onClick={() => setOffset(offset - PAGE_SIZE)}>上一页</Button>
          <Button type="button" variant="outline" size="sm" disabled={offset + PAGE_SIZE >= review.data.count} onClick={() => setOffset(offset + PAGE_SIZE)}>下一页</Button>
        </div>}
      </>}
      <a className="self-start underline" href={`/api/v1/curation/${path}?limit=${PAGE_SIZE}&offset=${offset}`} target="_blank" rel="noreferrer">查看本页人工参考 JSON</a>
    </div>}
  </details>;
}
