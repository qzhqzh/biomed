import { useRef, useState, type FormEvent } from "react";
import { ArrowRight, ArrowUpRight, ChevronLeft } from "lucide-react";
import { ErrorMessage, NoData } from "@/components/curation/Common";
import { HighlightedPassage } from "@/components/knowledge/AnnotationSource";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, FieldDescription, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { AppShell } from "@/layouts/AppShell";
import { curation, date, useCuration } from "@/lib/curation";
import { useNavigation, useUnsavedChanges } from "@/lib/navigation";
import { newRequestId } from "@/lib/review-request";

const endpoint = "knowledge/result-review/";
const labels = { retain: "保留", defer: "搁置", dismiss: "排除" } as const;
type Decision = keyof typeof labels;
type Item = {
  key: string; pmid: string; pmcid: string; title: string; quote: string; locator: string;
  zero_candidates: boolean; explicit_null_wording: boolean; decision: Decision | null; revision: number;
};
type Queue = { configured: boolean; has_table_queue?: boolean; practice?: boolean; items: Item[] };
type Findings = { statement: string; statements?: string[] };
type Version = Findings & { decision: Decision; note: string; revision: number; reviewed_at: string };
type Detail = {
  study_id: string; rule: string; practice: boolean; history: Version[];
  item: Item & Findings & {
    paragraph: string; start: number; end: number; version_id: string; source_sha256: string;
    passage_id: string; batch: string; note: string;
  };
};
const statusLabel = (decision: Decision | null) => decision ? labels[decision] : "待复核";

function withParam(url: URL, name: string, value: string) {
  const next = new URL(url);
  if (value) next.searchParams.set(name, value);
  else next.searchParams.delete(name);
  return next.pathname + next.search;
}

function PracticeNotice({ practice }: { practice?: boolean }) {
  return practice ? <p className="text-sm text-muted-foreground">练习模式 · 复核决定仅保存到本次练习。</p> : null;
}

function QueueView({ url }: { url: URL }) {
  const read = useCuration<Queue>(endpoint);
  if (read.error) return <ErrorMessage error={read.error} />;
  if (!read.data) return <p role="status">正在读取候选结果句…</p>;
  if (!read.data.configured) return <NoData title="尚未配置结果句队列" description="配置冻结研究的来源及回放文件后，可在这里核对原文。" />;

  const items = read.data.items;
  const zeroOnly = url.searchParams.get("scope") === "zero";
  const pmid = url.searchParams.get("pmid") || "";
  const state = url.searchParams.get("state") || "all";
  const papers = new Map<string, Item[]>();
  let visible = 0;
  for (const item of items) {
    if ((zeroOnly && !item.zero_candidates) || (pmid && !item.pmid.includes(pmid))) continue;
    if (state !== "all" && state !== (item.decision ?? "pending")) continue;
    const group = papers.get(item.pmid);
    if (group) group.push(item);
    else papers.set(item.pmid, [item]);
    visible += 1;
  }
  function filter(name: string, value: string) {
    history.replaceState(history.state, "", withParam(url, name, value));
  }
  return <div className="grid min-w-0 gap-4">
    <PracticeNotice practice={read.data.practice} />
    {read.data.has_table_queue && <Button asChild variant="outline" className="w-fit">
      <a href="/knowledge/result-review/tables/">按原表核对</a>
    </Button>}
    <Card><CardHeader>
      <CardTitle>结果句队列</CardTitle>
      <CardDescription>共 {items.length} 句。可按原流程有无候选和本人复核状态筛选。</CardDescription>
    </CardHeader><CardContent>
      <FieldGroup className="grid gap-3 sm:grid-cols-3">
        <Field><FieldLabel htmlFor="review-source">原流程文献范围</FieldLabel>
          <Select value={zeroOnly ? "zero" : "all"} onValueChange={value => filter("scope", value === "zero" ? value : "")}>
            <SelectTrigger id="review-source" className="w-full"><SelectValue /></SelectTrigger>
            <SelectContent><SelectGroup><SelectItem value="all">全部文献</SelectItem><SelectItem value="zero">历史零候选论文</SelectItem></SelectGroup></SelectContent>
          </Select>
        </Field>
        <Field><FieldLabel htmlFor="review-state">本人复核状态</FieldLabel>
          <Select value={state} onValueChange={value => filter("state", value === "all" ? "" : value)}>
            <SelectTrigger id="review-state" className="w-full"><SelectValue /></SelectTrigger>
            <SelectContent><SelectGroup>
              <SelectItem value="all">全部状态</SelectItem><SelectItem value="pending">待复核</SelectItem>
              {Object.entries(labels).map(([value, label]) => <SelectItem key={value} value={value}>{label}</SelectItem>)}
            </SelectGroup></SelectContent>
          </Select>
        </Field>
        <Field><FieldLabel htmlFor="review-pmid">文献 PMID</FieldLabel>
          <Input id="review-pmid" inputMode="numeric" placeholder="输入 PMID" value={pmid}
            onChange={event => filter("pmid", event.target.value.trim())} />
        </Field>
      </FieldGroup>
    </CardContent></Card>
    <p role="status" className="text-sm text-muted-foreground">当前范围有 {papers.size} 篇文献、{visible} 个结果句。</p>
    {visible === 0 && <NoData title="当前范围没有候选结果句" description="可调整文献范围、PMID 或复核状态。" />}
    {Array.from(papers, ([articleId, rows]) => <Card key={articleId}>
      <CardHeader>
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground"><span>PMID {articleId}</span>
          {rows[0].zero_candidates && <Badge variant="outline">历史零候选</Badge>}</div>
        <CardTitle lang="en" className="break-words leading-snug">{rows[0].title}</CardTitle>
      </CardHeader>
      <CardContent><ul className="divide-y">{rows.map(row => <li key={row.key} className="flex min-w-0 flex-wrap items-center gap-3 py-3 first:pt-0 last:pb-0">
        <div className="min-w-0 flex-1 basis-64">
          <p lang="en" className="line-clamp-3 break-words text-sm/relaxed">{row.quote}</p>
          <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
            <span className="break-all">{row.locator}</span><Badge variant={row.decision ? "secondary" : "outline"}>{statusLabel(row.decision)}</Badge>
          </div>
        </div>
        <Button variant="outline" size="sm" asChild><a href={withParam(url, "result", row.key)}>{row.revision ? "查看复核" : "核对原段"}<ArrowRight data-icon="inline-end" /></a></Button>
      </li>)}</ul></CardContent>
    </Card>)}
  </div>;
}

function Original({ data }: { data: Detail }) {
  const item = data.item;
  return <Card className="min-w-0"><CardHeader>
    <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">PMID {item.pmid}
      {item.zero_candidates && <Badge variant="outline">历史零候选</Badge>}</div>
    <CardTitle lang="en" className="break-words leading-snug">{item.title}</CardTitle>
    <CardDescription>已在冻结原段中定位候选句，虚线标出原文范围。</CardDescription>
  </CardHeader><CardContent className="grid min-w-0 gap-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-sm font-medium">英文原段</h3>
      <Button asChild variant="outline" size="sm"><a href={`https://pmc.ncbi.nlm.nih.gov/articles/${encodeURIComponent(item.pmcid)}/`} target="_blank" rel="noreferrer">出版全文<ArrowUpRight data-icon="inline-end" /></a></Button>
    </div>
    <blockquote lang="en" className="whitespace-pre-wrap break-words border-l-2 border-primary/40 pl-3 text-sm/relaxed">
      <HighlightedPassage text={item.paragraph} candidate={item} />
    </blockquote>
    <p className="break-all text-xs text-muted-foreground">{item.locator} · 字符 {item.start}–{item.end}</p>
    <details className="text-xs text-muted-foreground"><summary className="w-fit cursor-pointer">查看出处与版本</summary>
      <dl className="mt-2 grid gap-1.5 break-all">
        <div><dt>资料版本</dt><dd>{item.version_id}</dd></div>
        <div><dt>原文 SHA-256</dt><dd>{item.source_sha256}</dd></div>
        <div><dt>原处理批次</dt><dd>{item.batch}</dd></div>
        <div><dt>选句规则</dt><dd>{data.rule}</dd></div>
      </dl>
    </details>
  </CardContent></Card>;
}

function findingsOf(row: Findings): string[] {
  return row.statements ?? (row.statement ? [row.statement] : []);
}

function formRows(row: Findings) {
  const values = findingsOf(row);
  return (values.length ? values : [""]).map(text => ({ key: newRequestId(), text }));
}

function DecisionForm({ initial, reload }: { initial: Detail; reload: () => void }) {
  const [saved, setSaved] = useState(initial);
  const [decision, setDecision] = useState<Decision | "">(initial.item.decision ?? "");
  const [findings, setFindings] = useState(() => formRows(initial.item));
  const [note, setNote] = useState(initial.item.note || "");
  const [error, setError] = useState("");
  const [ack, setAck] = useState("");
  const [busy, setBusy] = useState(false);
  const request = useRef({ signature: "", id: "" });
  const trimmed = findings.map(f => f.text.trim());
  const statements = trimmed.filter(Boolean);
  const repeated = new Set(statements).size !== statements.length;
  const incomplete = (decision === "retain" || findings.length > 1) && trimmed.includes("");
  const dirty = decision !== (saved.item.decision ?? "") || JSON.stringify(statements) !== JSON.stringify(findingsOf(saved.item))
    || note !== (saved.item.note || "");
  const ready = Boolean(decision && dirty && !repeated && !incomplete);
  useUnsavedChanges(dirty || busy, "还有未保存的复核修改。");
  async function save(event: FormEvent) {
    event.preventDefault();
    if (busy || !ready) return;
    const body = { study_id: saved.study_id, previous_revision: saved.item.revision,
      practice: saved.practice, decision, statements, note: note.trim() };
    const signature = JSON.stringify(body);
    if (request.current.signature !== signature) request.current = { signature, id: newRequestId() };
    setBusy(true); setError(""); setAck("");
    try {
      const latest = await curation<Detail>(`${endpoint}${encodeURIComponent(saved.item.key)}/`, {
        method: "POST", body: JSON.stringify({ ...body, request_id: request.current.id }),
      });
      setSaved(latest); setDecision(latest.item.decision ?? "");
      setFindings(formRows(latest.item)); setNote(latest.item.note || "");
      setAck(`已保存第 ${latest.item.revision} 版复核。`); request.current = { signature: "", id: "" };
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存失败。");
    } finally { setBusy(false); }
  }
  return <Card className="min-w-0"><CardHeader>
    <CardTitle>我的复核</CardTitle>
    <CardDescription>{saved.item.revision ? `当前为第 ${saved.item.revision} 版 · ${statusLabel(saved.item.decision)}` : "选择取舍，保留时写下原文支持的发现。"} 复核决定只进入宽松层记录。</CardDescription>
  </CardHeader><CardContent>
    <form onSubmit={save}>
      <fieldset disabled={busy}><FieldGroup>
        <Field><FieldLabel htmlFor="review-decision">复核决定</FieldLabel>
          <Select disabled={busy} value={decision} onValueChange={value => { setDecision(value as Decision); setAck(""); }}>
            <SelectTrigger id="review-decision" className="w-full"><SelectValue placeholder="选择复核决定" /></SelectTrigger>
            <SelectContent><SelectGroup>{Object.entries(labels).map(([key, label]) => <SelectItem key={key} value={key}>{label}</SelectItem>)}</SelectGroup></SelectContent>
          </Select>
        </Field>
        <div className="grid gap-3">
          <p className="text-sm text-muted-foreground">同一句可以支持多项独立发现。按比较对象或终点分别填写，各项共用上方原句。</p>
          {findings.map((finding, i) => <Field key={finding.key}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <FieldLabel htmlFor={`review-statement-${finding.key}`}>发现陈述 {i + 1}{decision === "retain" ? "（必填）" : "（选填）"}</FieldLabel>
              {findings.length > 1 && <Button type="button" variant="ghost" size="sm" aria-label={`移除发现 ${i + 1}`}
                onClick={() => { setFindings(old => old.filter(v => v.key !== finding.key)); setAck(""); }}>移除</Button>}
            </div>
            <Textarea id={`review-statement-${finding.key}`} rows={3} maxLength={2000} required={decision === "retain"}
              value={finding.text} onChange={event => {
                const text = event.target.value;
                setFindings(old => old.map(v => v.key === finding.key ? { ...v, text } : v)); setAck("");
              }} />
          </Field>)}
          <Button className="w-fit" type="button" size="sm" variant="outline" disabled={findings.length >= 20}
            onClick={() => { setFindings(old => [...old, { key: newRequestId(), text: "" }]); setAck(""); }}>添加发现</Button>
          {repeated && <FieldDescription role="alert">发现陈述重复，请合并重复条目。</FieldDescription>}
        </div>
        <Field><FieldLabel htmlFor="review-note">复核理由（选填）</FieldLabel>
          <Textarea id="review-note" rows={2} maxLength={1000} value={note}
            onChange={event => { setNote(event.target.value); setAck(""); }} />
        </Field>
        {error && <><ErrorMessage error={error} /><Button type="button" className="w-fit" variant="outline"
          onClick={() => { if (!dirty || window.confirm("放弃未保存的修改并载入最新记录？")) reload(); }}>载入最新记录</Button></>}
        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" disabled={busy || !ready}>{busy ? "保存中…" : "保存复核"}</Button>
          {ack && <p role="status" className="text-sm">{ack}</p>}
        </div>
      </FieldGroup></fieldset>
    </form>
    {saved.history.length > 0 && <details className="mt-5 border-t pt-3 text-sm">
      <summary className="w-fit cursor-pointer">本人修订历史（{saved.history.length}）</summary>
      <ol className="mt-2 divide-y">{saved.history.map(v => <li key={v.revision} className="grid gap-1 py-2">
        <p className="font-medium">第 {v.revision} 版 · {statusLabel(v.decision)}</p>
        <time dateTime={v.reviewed_at} className="text-xs text-muted-foreground">{date(v.reviewed_at)}</time>
        {findingsOf(v).length > 0 && <ol className="list-decimal pl-5">{findingsOf(v).map((finding, index) =>
          <li key={index} className="whitespace-pre-wrap break-words">{finding}</li>)}</ol>}
        {v.note && <p className="whitespace-pre-wrap break-words text-muted-foreground">理由　{v.note}</p>}
      </li>)}</ol>
    </details>}
  </CardContent></Card>;
}

function DetailView({ id, back }: { id: string; back: string }) {
  const read = useCuration<Detail>(`${endpoint}${encodeURIComponent(id)}/`);
  return <div className="grid min-w-0 max-w-5xl gap-4">
    <div><Button asChild variant="outline" size="sm"><a href={back}><ChevronLeft data-icon="inline-start" />返回结果句队列</a></Button></div>
    {read.error ? <ErrorMessage error={read.error} /> : read.data ? <>
      <PracticeNotice practice={read.data.practice} />
      <Original data={read.data} />
      <DecisionForm key={id} initial={read.data} reload={read.refresh} />
    </> : <p role="status">正在核对冻结原文…</p>}
  </div>;
}

export default function ResultReviewApp() {
  const { url } = useNavigation();
  const id = url.searchParams.get("result");
  return <AppShell title="宽松候选复核" description="回到英文原文，复核旧筛选跳过的定量结果句。">
    {id ? <DetailView key={id} id={id} back={withParam(url, "result", "")} /> : <QueueView url={url} />}
  </AppShell>;
}
