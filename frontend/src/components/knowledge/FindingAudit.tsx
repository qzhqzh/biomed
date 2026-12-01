import { useState } from "react";
import { ErrorMessage } from "@/components/curation/Common";
import { Button } from "@/components/ui/button";
import { useCuration } from "@/lib/curation";

const FIELDS: Record<string, string> = {
  population: "研究人群", comparator: "对照", treatment: "干预", conditions: "条件",
  observed_feature: "观测指标", direction: "方向", significance: "显著性",
  result_group: "结果分组", reported_value: "数值表述", statement: "结论表述",
};

type Member = {
  id: string; group_id: string; context: Record<string, unknown>;
  result_group: string | null; value: string | null;
};
type Suggestion = {
  measure: string; locator: string; start: number; end: number; quote: string;
  differences: string[]; members: Member[];
};
type SourceComparison = {
  id: string;
  kind: "repeated_wording" | "shared_estimate" | "interval_difference";
  sources: { locator: string; start: number; end: number; quote: string; current: boolean }[];
  other_candidates: { id: string; group_id: string }[];
};
const COMPARISON = {
  repeated_wording: "两处原文措辞一致",
  shared_estimate: "两处报告相同的点估计和置信区间",
  interval_difference: "点估计相同，置信区间端点有差异",
};

type Report =
  | { status: "unavailable" | "not_generated" }
  | { status: "available"; stage_label: string; reason: string | null; reason_codes: string[];
      candidate_count: number; suggestion_count: number; suggestions: Suggestion[]; cross_passage?: SourceComparison[] };

function display(value: unknown): string {
  if (typeof value === "string" || typeof value === "number") return String(value);
  if (Array.isArray(value)) return value.map(display).filter(Boolean).join("、");
  return "";
}

export function FindingAudit({ id, onSelect }: { id: string; onSelect: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const audit = useCuration<Report>(open ? `knowledge/facts/${encodeURIComponent(id)}/finding-audit/` : null);
  const report = audit.data;
  return <details onToggle={(e) => setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer font-medium">离线分流与篇内重复线索</summary>
    {open && <div className="mt-3 flex flex-col gap-3 text-sm">
      <ErrorMessage error={audit.error}/>
      {audit.loading && <p role="status" className="text-muted-foreground">读取核对结果…</p>}
      {report?.status === "not_generated" && <p>本批次尚无这篇文献的核对报告。</p>}
      {report?.status === "unavailable" && <p>核对报告无法与当前来源版本及候选对应。</p>}
      {report?.status === "available" && <>
        <p><strong>{report.stage_label}</strong>{report.reason && <> · {report.reason}</>}</p>
        {report.reason_codes.length > 0 && <details>
          <summary className="cursor-pointer text-muted-foreground">查看原始分流原因</summary>
          <ul className="mt-2 list-inside list-disc break-all text-xs">{report.reason_codes.map(reason => <li key={reason}>{reason}</li>)}</ul>
        </details>}
        <p>本批次该文献有 {report.candidate_count} 条候选，同句比对检出 {report.suggestion_count} 组疑似重复。</p>
        {!report.suggestions.length && <p className="text-muted-foreground">当前候选未命中同一句、同一终点与数值的比对条件。</p>}
        {report.suggestions.map(group => <div key={group.locator + group.start} className="flex min-w-0 flex-col gap-2">
          <p>共同终点　<span lang="en">{group.measure}</span></p>
          <figure><figcaption className="text-xs text-muted-foreground">{group.locator} · 字符 [{group.start}, {group.end})</figcaption>
            <blockquote lang="en" className="mt-1 whitespace-pre-wrap break-words border-l-2 border-primary/40 pl-3">{group.quote}</blockquote>
          </figure>
          {group.differences.length > 0 && <p>需对照的字段　{group.differences.map(k => FIELDS[k] ?? k).join("、")}</p>}
          <ul className="divide-y">{group.members.map(member => <li key={member.id} className="flex flex-col gap-1 py-2">
            {member.id === id ? <strong>{member.group_id} · 当前候选</strong> :
              <Button variant="link" size="sm" className="h-auto self-start p-0" onClick={() => onSelect(member.id)}>{member.group_id} · 查看候选</Button>}
            {member.result_group && <p className="break-words">结果分组　<span lang="en">{member.result_group}</span></p>}
            {member.value && <p className="break-words">结果　<span lang="en">{member.value}</span></p>}
            {Object.entries(member.context).map(([key, value]) => <p key={key} className="break-words text-muted-foreground">{FIELDS[key]}　<span lang="en">{display(value) || "未提供"}</span></p>)}
          </li>)}</ul>
          <p className="text-muted-foreground">候选与各自出处分别保留，是否为同一发现由核读人判断。</p>
        </div>)}
        {report.cross_passage?.map(link => <section
          key={link.id}
          className="flex flex-col gap-2 border-t pt-3">
          <h4 className="font-medium">{COMPARISON[link.kind]}</h4>
          {link.sources.map(source => <figure key={source.locator + source.start}>
            <figcaption className="text-xs text-muted-foreground">{source.current ? "本候选出处" : "篇内对照出处"} · {source.locator} · 字符 [{source.start}, {source.end})</figcaption>
            <blockquote lang="en" className="mt-1 whitespace-pre-wrap break-words border-l-2 border-primary/40 pl-3">{source.quote}</blockquote>
          </figure>)}
          {link.kind !== "repeated_wording" && <p className="text-muted-foreground">请对照研究人群、比较对象、终点和时间，再判断两处统计量的关系。</p>}
          {link.other_candidates.map(other => <Button key={other.id} variant="link" size="sm" className="h-auto self-start p-0" onClick={() => onSelect(other.id)}>
            {other.group_id} · 核对另一段的候选
          </Button>)}
        </section>)}
      </>}
    </div>}
  </details>;
}
