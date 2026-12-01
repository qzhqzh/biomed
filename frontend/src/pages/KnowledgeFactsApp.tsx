import { useState, type FormEvent } from "react";
import { ArrowRight, ArrowUpRight, ChevronLeft, ChevronRight, Search } from "lucide-react";
import { ErrorMessage, NoData } from "@/components/curation/Common";
import { LiteratureFactReview } from "@/components/knowledge/LiteratureFactReview";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { AppShell } from "@/layouts/AppShell";
import { useCuration, type Session } from "@/lib/curation";
import { knowledgeLabel } from "@/lib/knowledge-candidates";
import { REVIEW_STATES, tierLabel, type FactList, type IncompletePapers, type LiteratureFact } from "@/lib/knowledge-facts";
import { navigate } from "@/lib/navigation";

const PAGE_SIZE = 20;

function move(params: Record<string, string>) {
  const url = new URL(window.location.href);
  url.searchParams.delete("fact");
  for (const [key, value] of Object.entries(params)) {
    if (value) url.searchParams.set(key, value);
    else url.searchParams.delete(key);
  }
  navigate(url.pathname + url.search);
}

function Pager({ page, hasNext, onPage }: { page: number; hasNext: boolean; onPage: (page: number) => void }) {
  if (page === 1 && !hasNext) return null;
  return <nav aria-label="结果分页" className="flex items-center justify-end gap-3">
    <Button size="sm" variant="outline" disabled={page <= 1} onClick={() => onPage(page - 1)}><ChevronLeft data-icon="inline-start" />上一页</Button>
    <span className="text-xs text-muted-foreground">第 {page} 页</span>
    <Button size="sm" variant="outline" disabled={!hasNext} onClick={() => onPage(page + 1)}>下一页<ChevronRight data-icon="inline-end" /></Button>
  </nav>;
}

function IncompleteList({ page }: { page: number }) {
  const list = useCuration<IncompletePapers>(`knowledge/facts/unprocessed/?page=${page}`);
  return <Card>
    <CardHeader>
      <CardTitle>提取未完成的文献{list.data && `（${list.data.count}）`}</CardTitle>
      <CardDescription>按原批次查看失败或部分完成的文献。后续恢复的结果可按 PMID 查询。</CardDescription>
    </CardHeader>
    <CardContent className="flex flex-col gap-4">
      <ErrorMessage error={list.error} />
      {list.loading && <Skeleton className="h-28" />}
      {list.data && <>
        {list.data.results.length ? <ul className="divide-y">{list.data.results.map((paper) =>
          <li key={paper.batch_id + paper.pmid} className="flex flex-col items-start gap-2 py-4 first:pt-0 last:pb-0">
            <p className="text-sm font-medium">{paper.title || `PMID ${paper.pmid}`}</p>
            <p className="text-sm">{paper.reason}</p>
            <p className="break-all text-xs text-muted-foreground">PMID {paper.pmid} · {paper.batch_id}{paper.passage_count != null && ` · 已保存 ${paper.passage_count} 段`}</p>
            <div className="flex flex-wrap gap-4 text-sm">
              {paper.source_url && <a className="inline-flex items-center gap-1 underline underline-offset-2" href={paper.source_url}>查看文献<ArrowUpRight className="size-4" /></a>}
              <a className="underline underline-offset-2" href={`/knowledge/facts/?pmid=${encodeURIComponent(paper.pmid)}`}>查看本篇已提取的事实</a>
            </div>
          </li>)}</ul> : <NoData title="这一页没有未完成记录" description="可到工作流查看批次执行情况。" />}
        <Pager page={page} hasNext={list.data.next_page != null} onPage={(next) => move({ page: String(next) })} />
      </>}
    </CardContent>
  </Card>;
}

function FactRow({ item, onOpen }: { item: LiteratureFact; onOpen: (id: string) => void }) {
  const latestText = item.current_revision || item.latest_review?.revision || item.statement;
  const result = item.results[0];
  return <li className="flex min-w-0 flex-col gap-2 py-4 first:pt-0 last:pb-0">
    <div className="flex flex-wrap items-center gap-2">
      <Badge variant={item.tier === "strict" ? "secondary" : "outline"}>{tierLabel(item)}</Badge>
      <Badge variant="outline">{REVIEW_STATES[item.review_status]}</Badge>
      {item.source_review_blocked && <Badge variant="destructive">原候选有审核异议</Badge>}
      <span className="text-xs text-muted-foreground">{knowledgeLabel(item.relation)}</span>
      {item.member_count > 1 && <span className="text-xs text-muted-foreground">{item.member_count} 条候选合并</span>}
    </div>
    <div className="flex min-w-0 flex-wrap items-start justify-between gap-x-5 gap-y-2">
      <div className="flex min-w-0 flex-1 basis-72 flex-col gap-1">
        {result?.measure && <p className="text-xs font-medium">{result.measure}</p>}
        <p className="line-clamp-3 break-words text-sm/relaxed font-medium">{latestText}</p>
        {result?.value != null && !latestText.includes(String(result.value)) && <p className="line-clamp-2 break-words text-sm">原始结果　{result.value}</p>}
        {(result?.group || item.population) && <p className="line-clamp-2 break-words text-xs/relaxed">组别　{result?.group || item.population}</p>}
        {item.scope && <p className="text-xs text-muted-foreground">研究范围　{item.scope}</p>}
        <p className="line-clamp-2 text-xs/relaxed text-muted-foreground">{item.article.title}</p>
        <p className="break-all text-xs text-muted-foreground">
          PMID {item.article.pmid || "未提供"}{item.source_locator && ` · ${item.source_locator}`}
          {item.same_passage_count > 1 && ` · 同段 ${item.same_passage_count} 条结论`}
        </p>
      </div>
      <Button variant="outline" size="sm" onClick={() => onOpen(item.id)}>查看并核读<ArrowRight data-icon="inline-end" /></Button>
    </div>
  </li>;
}

export default function KnowledgeFactsApp() {
  const params = new URLSearchParams(location.search);
  const tab = params.get("view") === "unprocessed" ? "unprocessed" : params.get("tier") === "strict" ? "strict" : "broad";
  const pageNum = Number(params.get("page"));
  const page = Number.isSafeInteger(pageNum) && pageNum > 0 ? pageNum : 1;
  const pmid = params.get("pmid") || "";
  const run = params.get("source_run") || "";
  const state = params.get("review_status") || "";
  const [input, setInput] = useState(pmid);
  const [runInput, setRunInput] = useState(run);
  const [stateInput, setStateInput] = useState(state);
  const [selectedId, setSelectedId] = useState(params.get("fact"));
  const query = new URLSearchParams({ tier: tab, limit: String(PAGE_SIZE), offset: String((page - 1) * PAGE_SIZE) });
  if (pmid) query.set("pmid", pmid);
  if (run) query.set("source_run", run);
  if (state) query.set("review_status", state);
  const list = useCuration<FactList>(tab === "unprocessed" ? null : `knowledge/facts/?${query}`);
  const data = list.data;
  const session = useCuration<Session>("session/");
  const runs = Array.from(new Set([...(run ? [run] : []), ...(data?.runs || []), ...(data?.source_run ? [data.source_run] : [])]));

  function openFact(id: string | null) {
    const url = new URL(location.href);
    if (id) url.searchParams.set("fact", id);
    else url.searchParams.delete("fact");
    history.replaceState(history.state, "", url);
    setSelectedId(id);
  }

  function search(event: FormEvent) {
    event.preventDefault();
    move({ pmid: input.trim(), source_run: runInput, review_status: stateInput, page: "" });
  }

  return <AppShell title="文献事实" description="按论文核读原文支持的事实，查看其中已通过下游离线适配的知识。" actions={<div className="flex flex-wrap gap-2">
    <Button asChild variant="outline"><a href="/knowledge/blind-reading/">文献独立核读</a></Button>
    {session.data?.can_review_results === true && <Button asChild variant="outline"><a href={pmid ? `/knowledge/result-review/?pmid=${encodeURIComponent(pmid)}` : "/knowledge/result-review/"}>宽松候选复核</a></Button>}
  </div>}>
    <Tabs value={tab} onValueChange={(value) => move({ view: value === "unprocessed" ? value : "", tier: value === "strict" ? value : "", page: "" })} className="gap-4">
      <TabsList aria-label="知识层级与提取进度">
        <TabsTrigger value="broad">一级 · 文献事实</TabsTrigger>
        <TabsTrigger value="strict">二级 · 可对接知识</TabsTrigger>
        <TabsTrigger value="unprocessed">提取未完成</TabsTrigger>
      </TabsList>
      {tab === "unprocessed" ? <TabsContent value="unprocessed"><IncompleteList page={page} /></TabsContent> :
        <TabsContent value={tab} className="flex min-w-0 flex-col gap-4">
          <Card>
            <CardHeader>
              <CardTitle>选择核读范围</CardTitle>
              <CardDescription>{data?.source_run ? `当前批次　${data.source_run}` : "按批次查看事实，也可通过 PMID 定位文章。"}</CardDescription>
            </CardHeader>
            <CardContent>
              <form onSubmit={search}>
                <FieldGroup className="grid items-end gap-3 sm:grid-cols-2 lg:grid-cols-[minmax(12rem,1.6fr)_minmax(8rem,1fr)_minmax(8rem,1fr)_auto]">
                  <Field><FieldLabel htmlFor="fact-batch">处理批次</FieldLabel>
                    <Select value={runInput || "auto"} onValueChange={(value) => setRunInput(value === "auto" ? "" : value)}>
                      <SelectTrigger id="fact-batch" className="w-full min-w-0"><SelectValue /></SelectTrigger>
                      <SelectContent><SelectGroup>
                        <SelectItem value="auto">最近匹配批次</SelectItem>
                        {runs.map((value) => <SelectItem key={value} value={value}>{value}</SelectItem>)}
                      </SelectGroup></SelectContent>
                    </Select>
                  </Field>
                  <Field><FieldLabel htmlFor="fact-pmid">文献 PMID</FieldLabel>
                    <Input id="fact-pmid" value={input} onChange={(event) => setInput(event.target.value)} inputMode="numeric" pattern="[0-9]*" placeholder="输入 PMID" />
                  </Field>
                  <Field><FieldLabel htmlFor="fact-review-filter">核读状态</FieldLabel>
                    <Select value={stateInput || "all"} onValueChange={(value) => setStateInput(value === "all" ? "" : value)}>
                      <SelectTrigger id="fact-review-filter" className="w-full"><SelectValue /></SelectTrigger>
                      <SelectContent><SelectGroup><SelectItem value="all">全部状态</SelectItem>{Object.entries(REVIEW_STATES).map(([key, value]) =>
                        <SelectItem key={key} value={key}>{value}</SelectItem>)}</SelectGroup></SelectContent>
                    </Select>
                  </Field>
                  <Button type="submit"><Search data-icon="inline-start" />查询</Button>
                </FieldGroup>
              </form>
            </CardContent>
          </Card>
          <Card>
            <CardHeader>
              <CardTitle>{tab === "strict" ? "可对接知识" : "文献事实"}{data && `（${data.count}）`}</CardTitle>
              <CardDescription>
                {data ? `该范围有 ${data.summary.candidates} 条原始候选，整理出 ${data.summary.broad} 条可核读事实，其中 ${data.summary.strict} 条通过离线适配。` : list.loading ? "正在读取当前范围。" : null}
              </CardDescription>
            </CardHeader>
            <CardContent className="flex min-w-0 flex-col gap-4">
              <ErrorMessage error={list.error} />
              {list.loading && <Skeleton className="h-32" />}
              {data && <>
                {data.results.length ? <ul className="divide-y">{data.results.map((item) => <FactRow key={item.id} item={item} onOpen={openFact} />)}</ul> :
                  <NoData title={tab === "strict" ? "当前范围没有符合条件的可对接知识" : "当前范围没有符合条件的文献事实"} description={tab === "strict" ? "可切换到一级文献事实，核对已保留的研究结论。" : "可调整批次、PMID 或核读状态，或查看未完成提取的文献。"} />}
                <Pager page={page} hasNext={data.offset + data.limit < data.count} onPage={(next) => move({ page: String(next) })} />
              </>}
            </CardContent>
          </Card>
        </TabsContent>}
    </Tabs>
    {selectedId && <LiteratureFactReview id={selectedId} onClose={() => openFact(null)} onRelated={openFact} onReviewed={list.refresh} />}
  </AppShell>;
}
