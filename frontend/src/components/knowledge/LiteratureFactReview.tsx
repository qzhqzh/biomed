import { useState, type FormEvent } from "react";
import { ArrowUpRight, Check, ChevronLeft, ChevronRight, Download, X } from "lucide-react";

import { ErrorMessage } from "@/components/curation/Common";
import { FindingAudit } from "@/components/knowledge/FindingAudit";
import { PassageAnnotation } from "@/components/knowledge/PassageAnnotation";
import { ResultFields } from "@/components/knowledge/KnowledgeRecordSources";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { curation, date, useCuration, type Session } from "@/lib/curation";
import { knowledgeLabel } from "@/lib/knowledge-candidates";
import { REVIEW_STATES, tierLabel, type Decision, type FactDetail, type FactReview } from "@/lib/knowledge-facts";
import { useUnsavedChanges } from "@/lib/navigation";

function ReviewHistory({ reviews }: { reviews: FactReview[] }) {
  if (!reviews.length) return null;
  return <details>
    <summary className="cursor-pointer font-medium">审核记录（{reviews.length}）</summary>
    <ol className="mt-3 flex flex-col gap-4">{reviews.map((review) => <li key={review.id} className="flex flex-col gap-1">
      <p><strong>{REVIEW_STATES[review.decision]}</strong> · {review.actor} · {date(review.created_at)}</p>
      {review.revision && <p className="whitespace-pre-wrap break-words">修订结论　{review.revision}</p>}
      {review.reason && <p className="whitespace-pre-wrap break-words text-muted-foreground">{review.reason}</p>}
    </li>)}</ol>
  </details>;
}

function SourcePassage({ source, item }: { source: FactDetail["sources"][number]; item: FactDetail }) {
  return <figure className="flex flex-col gap-2">
    <figcaption className="break-all text-xs text-muted-foreground">{source.locator} · 字符 {source.start}–{source.end}</figcaption>
    <blockquote lang="en" className="whitespace-pre-wrap break-words border-l-2 border-primary/40 pl-3 text-sm/relaxed">
      {source.quote}
    </blockquote>
    {source.text && source.text !== source.quote && <details>
      <summary className="cursor-pointer text-muted-foreground">展开完整段落</summary>
      <p lang="en" className="mt-2 whitespace-pre-wrap break-words text-sm/relaxed">{source.text}</p>
    </details>}
    <PassageAnnotation passageId={source.passage_id} candidateId={item.id} candidateAnchor={source} candidateStatement={item.statement} title={source.locator} />
  </figure>;
}

function SharedPassage({ group, currentId, item, onSelect }: { group: FactDetail; currentId: string; item: FactDetail | null; onSelect: (id: string) => void }) {
  const facts = [group, ...group.related];
  const index = facts.findIndex((fact) => fact.id === currentId);
  const source = group.sources[0];
  return <section aria-label="同段合看" className="flex flex-col gap-3 rounded-lg border p-4">
    <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-sm font-medium">同段合看</h3>
      <span className="text-muted-foreground">同一段落的 {facts.length} 条结论</span>
    </div>
    {source && <details open>
      <summary className="cursor-pointer text-muted-foreground">共享原文 · {source.locator}</summary>
      <blockquote lang="en" className="mt-2 max-h-56 overflow-y-auto whitespace-pre-wrap break-words border-l-2 border-primary/40 pl-3 text-sm/relaxed">
        {source.text || source.quote}
      </blockquote>
    </details>}
    {source && item && <PassageAnnotation key={item.id} passageId={source.passage_id} candidateId={item.id}
      candidateAnchor={item.sources.find(s => s.passage_id === source.passage_id)} candidateStatement={item.statement} title={group.article.title}/>}
    <details><summary className="cursor-pointer">浏览本段全部结论</summary>
      <ol className="mt-2 divide-y">{facts.map((fact, pos) => <li key={fact.id}>
        <button type="button" disabled={fact.id === currentId} aria-current={fact.id === currentId ? "true" : undefined}
          className="flex w-full items-start gap-2 rounded-sm py-2 text-left hover:underline focus-visible:outline-2 disabled:font-semibold"
          onClick={() => onSelect(fact.id)}>
          <span className="text-muted-foreground tabular-nums">{pos + 1}</span>
          <span className="min-w-0 break-words">
            {fact.results[0]?.measure && <span className="mr-2">{fact.results[0].measure}</span>}
            {fact.statement}
            {(fact.results[0]?.group || fact.population) && <span className="block text-muted-foreground">{fact.results[0]?.group || fact.population}</span>}
          </span>
        </button>
      </li>)}</ol>
    </details>
    <nav aria-label="同段结论切换" className="flex flex-wrap items-center gap-2">
      <Button size="sm" variant="outline" disabled={index <= 0} onClick={() => onSelect(facts[index - 1].id)}><ChevronLeft data-icon="inline-start" />上一条</Button>
      <span className="tabular-nums">{index + 1} / {facts.length}</span>
      <Button size="sm" variant="outline" disabled={index + 1 >= facts.length} onClick={() => onSelect(facts[index + 1].id)}>下一条<ChevronRight data-icon="inline-end" /></Button>
    </nav>
  </section>;
}

export function LiteratureFactReview({ id, onClose, onRelated, onReviewed }: { id: string; onClose: () => void; onRelated: (id: string) => void; onReviewed: () => void }) {
  const detail = useCuration<FactDetail>(`knowledge/facts/${encodeURIComponent(id)}/`);
  const session = useCuration<Session>("session/");
  const [decision, setDecision] = useState<Decision>("confirmed");
  const [reason, setReason] = useState("");
  const [revision, setRevision] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [sharedGroup, setSharedGroup] = useState<FactDetail | null>(null);
  const item = detail.data?.members.some((member) => member.id === id) ? detail.data : null;
  const currentRevision = item?.current_revision || item?.latest_review?.revision;
  const group = sharedGroup ?? (item?.related?.length ? item : null);
  const sources = item?.sources.filter((source) => !group || source.passage_id !== group.sources[0]?.passage_id) || [];
  const dirty = Boolean(reason || revision || decision !== "confirmed");
  useUnsavedChanges(dirty || busy, "这条事实还有未保存的核读记录。");

  function canLeaveReview() {
    return !busy && (!dirty || window.confirm("核读记录尚未提交，确定离开这条结论吗？"));
  }

  function switchFact(nextId: string, keepShared = true) {
    if (!canLeaveReview()) return;
    setSharedGroup(keepShared ? group : null);
    setDecision("confirmed"); setRevision(""); setReason(""); setError(""); setNotice("");
    onRelated(nextId);
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!item || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await curation(`knowledge/facts/${encodeURIComponent(id)}/review/`, {
        method: "POST",
        body: JSON.stringify({ decision, reason: reason.trim(), revision: decision === "revised" ? revision.trim() : "", previous_review_id: item.latest_review?.id ?? null }),
      });
      setNotice(`已保存 · ${REVIEW_STATES[decision]}`);
      setSharedGroup(group);
      setReason(""); setRevision(""); setDecision("confirmed");
      detail.refresh(); onReviewed();
    } catch (err) {
      setError(err instanceof Error ? err.message : "核读记录保存失败。");
    } finally { setBusy(false); }
  }

  return <Sheet open onOpenChange={(open) => { if (!open && canLeaveReview()) onClose(); }}>
    <SheetContent showCloseButton={false} className="gap-0 data-[side=right]:w-full data-[side=right]:sm:max-w-3xl">
      <SheetHeader className="border-b">
        <div className="flex items-center justify-between gap-2">
          <SheetTitle>事实与原文核读</SheetTitle>
          <Button autoFocus aria-label="关闭核读面板" variant="ghost" size="icon-sm" disabled={busy} onClick={() => { if (canLeaveReview()) onClose(); }}><X /></Button>
        </div>
        <SheetDescription>{(item ?? group)?.article.title || "文献事实详情"}</SheetDescription>
      </SheetHeader>
      <div className="flex min-h-0 flex-col gap-5 overflow-y-auto p-5 sm:p-6">
        <ErrorMessage error={detail.error} />
        {group && <SharedPassage group={group} currentId={item?.id ?? id} item={item} onSelect={switchFact} />}
        {notice && <p role="status" className="flex items-center gap-2 text-sm"><Check className="size-4" />{notice}</p>}
        {detail.loading && <Skeleton className="h-24 w-full" />}
        {item && <>
          <section className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant={item.tier === "strict" ? "secondary" : "outline"}>{tierLabel(item)}</Badge>
              <Badge variant="outline">{REVIEW_STATES[item.review_status]}</Badge>
              <span className="text-muted-foreground">{knowledgeLabel(item.relation)}</span>
            </div>
            {item.source_review_blocked && <Alert variant="destructive">
              <AlertTitle>原候选有审核异议</AlertTitle>
              <AlertDescription>
                {item.tier === "strict" && <p>原始载荷曾通过离线校验，当前暂停下载。</p>}
                <ul>{item.members.map((member) => {
                  const issues = [
                    member.human_status === "flagged" && "人工抽查发现问题",
                    member.publication_status === "withdrawn" && "已撤回",
                    member.ai_status === "fail" && "AI 审核未通过",
                  ].filter(Boolean);
                  return issues.length ? <li key={member.id}>
                    <a className="underline" href={`/knowledge/candidates/?candidate=${encodeURIComponent(member.id)}`}>{member.group_id}</a> · {issues.join("、")}
                  </li> : null;
                })}</ul>
              </AlertDescription>
            </Alert>}
            <h3 className="text-sm font-medium">提取结论</h3>
            <p lang="en" className="whitespace-pre-wrap break-words text-base/relaxed">{item.statement}</p>
            <ResultFields results={item.results} />
            <FindingAudit key={id} id={id} onSelect={nextId => switchFact(nextId, false)} />
            {currentRevision && <div className="rounded-lg bg-muted p-3">
              <h4 className="mb-1 font-medium">人工修订结论</h4>
              <p className="whitespace-pre-wrap break-words text-sm/relaxed">{currentRevision}</p>
            </div>}
            <dl className="grid gap-2 text-sm/relaxed">
              {([["研究范围", item.scope], ["研究人群", item.population], ["观察特征", item.observed_feature], ["治疗或干预", item.treatment],
                ["比较对象", item.comparator], ["结果方向", item.direction && knowledgeLabel(item.direction)], ["统计显著性", item.significance && knowledgeLabel(item.significance)],
                ["适用条件", item.conditions.join("；")]] as const)
                .filter(([, value]) => value).map(([label, value]) => <div key={label} className="grid grid-cols-[5em_minmax(0,1fr)] gap-2"><dt className="text-muted-foreground">{label}</dt><dd className="whitespace-pre-wrap break-words">{value}</dd></div>)}
            </dl>
            <p className="text-xs text-muted-foreground">{item.target_reason}</p>
            {item.payload_download_url && <Button size="sm" variant="outline" className="self-start" asChild>
              <a href={item.payload_download_url} download><Download data-icon="inline-start" />下载原始离线载荷</a>
            </Button>}
            {item.tier === "strict" && !item.payload_download_url && !item.source_review_blocked && !currentRevision && item.review_status !== "rejected" &&
              <p className="text-xs text-muted-foreground">当前未找到可下载的冻结 JSON 文件。</p>}
            {item.tier === "strict" && currentRevision && <p className="text-xs">离线校验对应原始记录，修订后的结论需重新适配。</p>}
            {item.tier === "strict" && item.review_status === "rejected" && <p className="text-xs">离线格式曾通过。审核者已驳回该结论，原因见审核记录。</p>}
          </section>
          <Separator />
          <section className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-medium">{group ? "本条来源" : "支持原文"}</h3>
              <div className="flex flex-wrap items-center gap-1">
              {item.article.material_id && <Button size="sm" variant="link" asChild>
                <a href={`/evidence/sources/papers/?material=${encodeURIComponent(item.article.material_id)}&version=${encodeURIComponent(item.article.version_id)}`}>查看本库原文<ArrowUpRight data-icon="inline-end" /></a>
              </Button>}
              {item.article.pmid && <Button size="sm" variant="link" asChild>
                <a href={`https://pubmed.ncbi.nlm.nih.gov/${encodeURIComponent(item.article.pmid)}/`} target="_blank" rel="noreferrer">PMID {item.article.pmid}<ArrowUpRight data-icon="inline-end" /></a>
              </Button>}
              </div>
            </div>
            {!group && sources[0] && <SourcePassage source={sources[0]} item={item} />}
            {sources.length > (group ? 0 : 1) && <details><summary className="cursor-pointer">{group ? "补充引文" : "其余引文"}（{group ? sources.length : sources.length - 1}）</summary>
              <div className="mt-3 flex flex-col gap-4">{(group ? sources : sources.slice(1)).map((source, index) =>
                <SourcePassage key={`${source.passage_id}-${source.start}-${index}`} source={source} item={item} />)}</div>
            </details>}
            <details><summary className="cursor-pointer text-muted-foreground">来源版本与原始候选（{item.member_count}）</summary>
              <p className="my-2 break-all text-muted-foreground">版本 {item.article.version_id} · 批次 {item.source_run}</p>
              <ul className="flex flex-wrap gap-x-3 gap-y-1">{item.members.map((member) => <li key={member.id}>
                <a className="underline underline-offset-2" href={`/knowledge/candidates/?candidate=${encodeURIComponent(member.id)}`}>{member.group_id}</a>
              </li>)}</ul>
            </details>
          </section>
          <Separator />
          <section className="flex flex-col gap-3">
            <h3 className="text-sm font-medium">人工核读</h3>
            <ErrorMessage error={session.error} />
            {session.data?.can_review ? <form onSubmit={submit}>
              <FieldGroup>
                <Field><FieldLabel htmlFor="fact-decision">核读结果</FieldLabel>
                  <Select value={decision} disabled={busy} onValueChange={(value) => setDecision(value as Decision)}>
                    <SelectTrigger id="fact-decision"><SelectValue /></SelectTrigger>
                    <SelectContent><SelectGroup><SelectItem value="confirmed">确认结论</SelectItem><SelectItem value="revised">修订结论</SelectItem><SelectItem value="rejected">驳回结论</SelectItem></SelectGroup></SelectContent>
                  </Select>
                </Field>
                {decision === "revised" && <Field><FieldLabel htmlFor="fact-revision">修订后的完整结论</FieldLabel>
                  <Textarea id="fact-revision" required maxLength={10000} disabled={busy} value={revision} onChange={(event) => setRevision(event.target.value)} />
                </Field>}
                <Field><FieldLabel htmlFor="fact-reason">{decision === "rejected" ? "驳回理由（必填）" : "核读说明（选填）"}</FieldLabel>
                  <Textarea id="fact-reason" maxLength={10000} required={decision === "rejected"} disabled={busy} value={reason} onChange={(event) => setReason(event.target.value)} />
                </Field>
                <div className="flex flex-wrap items-center gap-3">
                  <Button type="submit" disabled={busy || (decision === "revised" && !revision.trim()) || (decision === "rejected" && !reason.trim())}>{busy ? "保存中…" : "保存核读记录"}</Button>
                  <span className="text-muted-foreground">核读人　{session.data.username}</span>
                </div>
              </FieldGroup>
            </form> : session.data?.username ? <p>当前账号没有审核权限。</p> : session.data && <Button size="sm" variant="outline" className="self-start" asChild>
              <a data-native-navigation href={`/accounts/login/?next=${encodeURIComponent(location.pathname + location.search)}`}>登录后核读</a>
            </Button>}
            <ErrorMessage error={error} />
            {error && <Button size="sm" variant="outline" className="self-start" onClick={() => { detail.refresh(); setError(""); }}>读取最新审核记录</Button>}
            <ReviewHistory reviews={item.reviews} />
          </section>
        </>}
      </div>
    </SheetContent>
  </Sheet>;
}
