import { useRef, useState, type FormEvent } from "react";
import { AppShell } from "@/layouts/AppShell";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { curation, useCuration } from "@/lib/curation";
import { EVIDENCE_TYPES } from "@/lib/passage-annotations";
import { newRequestId } from "@/lib/review-request";
import { useUnsavedChanges } from "@/lib/navigation";

type Paper = { pmid: string; pmcid: string; title: string };
type Finding = { kind: string; locator: string; quote: string; statement: string; relation: string };
type Outcome = { findings: Finding[]; seconds: number | null; reading_method?: string; seen_model: boolean; explicit_zero: boolean };
type Reading = { revision: number; outcome: Outcome };
type Simulation = { papers: number; readings: number; full_text: number; with_candidates: number; without_candidates: number; passages: number; cells: number };
type Panel = { simulation?: Simulation; configured: boolean; practice: boolean; study_id: string; papers: Paper[]; readings: Record<string, Reading> };
const endpoint = "knowledge/blind-reading/";
const empty = (): Finding => ({ kind: "passage", locator: "", quote: "", statement: "", relation: "unspecified" });
const inputClass = "h-9 w-full rounded-md border bg-background px-2";
const labelClass = "grid gap-1.5 text-sm";

function ReviewForm({ paper, studyId, prior, onSaved, onBack }: {
  paper: Paper; studyId: string; prior?: Reading; onSaved: (data: Reading) => void; onBack: () => void;
}) {
  const [items, setItems] = useState(() => (prior?.outcome.findings ?? [empty()]).map(v => ({ ...v, key: newRequestId() })));
  const [seconds, setSeconds] = useState(String(prior?.outcome.seconds ?? ""));
  const [method, setMethod] = useState(prior?.outcome.reading_method ?? "");
  const [zero, setZero] = useState(prior?.outcome.explicit_zero ?? false);
  const [finished, setFinished] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const request = useRef({ id: "", body: "" });
  useUnsavedChanges(dirty || busy, "本篇还有未保存的核读。");
  function edit(index: number, field: keyof Finding, value: string) {
    setItems(old => old.map((row, idx) => idx === index ? { ...row, [field]: value } : row));
  }
  async function save(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setBusy(true); setError(""); setMessage("");
    const data = {
      study_id: studyId, pmid: paper.pmid, previous_revision: prior?.revision ?? 0,
      reading_method: method, seen_model: method === "workbench_candidates" || method === "prior_exposure", seconds: seconds ? Number(seconds) : null,
      explicit_zero: zero, finished, findings: zero ? [] : items.map(row => ({
        kind: row.kind, locator: row.locator, quote: row.quote, statement: row.statement, relation: row.relation,
      })),
    };
    const signature = JSON.stringify(data);
    if (request.current.body !== signature) request.current = { id: newRequestId(), body: signature };
    try {
      const result = await curation<Reading>(endpoint, { method: "POST", body: JSON.stringify({ ...data, request_id: request.current.id }) });
      onSaved(result); setDirty(false); setFinished(false); setMessage("本篇核读已保存。"); request.current = { id: "", body: "" };
    } catch (err) { setError(err instanceof Error ? err.message : "提交失败。"); }
    finally { setBusy(false); }
  }
  return <div className="grid max-w-3xl gap-4">
    <div><Button type="button" variant="outline" onClick={() => {
      if (!busy && (!dirty || window.confirm("放弃本页尚未保存的填写？"))) onBack();
    }}>返回文献列表</Button></div>
    <Card><CardHeader><CardTitle lang="en">{paper.title}</CardTitle></CardHeader>
      <CardContent className="flex flex-wrap items-center gap-3 text-sm">
        <span>PMID {paper.pmid}</span><Button asChild variant="outline"><a href={`https://pmc.ncbi.nlm.nih.gov/articles/${paper.pmcid}/`} target="_blank" rel="noreferrer">阅读英文全文及结果表 ↗</a></Button>
      </CardContent></Card>
    <form className="grid gap-5" onSubmit={save} onChange={() => { setDirty(true); setMessage(""); }}>
      <fieldset disabled={busy} className="grid gap-4">
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={zero} onChange={e => setZero(e.target.checked)} />已核过全文，本次范围内没有发现</label>
        {!zero && items.map((row, i) => <Card key={row.key}><CardHeader className="flex-row items-center justify-between">
          <CardTitle>发现 {i+1}</CardTitle>{items.length>1 && <Button type="button" variant="ghost" onClick={() => {setItems(old=>old.filter((_,j)=>j!==i));setDirty(true);}}>移除</Button>}</CardHeader>
          <CardContent className="grid gap-4"><label className={labelClass}>独立发现<Textarea required value={row.statement} onChange={e=>edit(i,"statement",e.target.value)} placeholder="写明研究人群、比较对象、终点及方向。" /></label>
            <div className="grid gap-3 sm:grid-cols-2"><label className={labelClass}>证据类型<select className={inputClass} value={row.relation} onChange={e=>edit(i,"relation",e.target.value)}>
              <option value="unspecified">尚未核定</option>{Object.entries(EVIDENCE_TYPES).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
              <label className={labelClass}>原文位置<select className={inputClass} value={row.kind} onChange={e=>edit(i,"kind",e.target.value)}>
                <option value="passage">正文或摘要</option><option value="table">结果表单元格</option><option value="other">其他位置，待定位</option></select></label></div>
            <label className={labelClass}>英文原句或原表数值<Textarea required value={row.quote} onChange={e=>edit(i,"quote",e.target.value)} /></label>
            <label className={labelClass}>定位符{row.kind==="other" ? "（必填）" : "（引文唯一时可留空）"}<Input value={row.locator} required={row.kind==="other"} onChange={e=>edit(i,"locator",e.target.value)} placeholder={row.kind==="table" ? "例如 table-wrap:3/r:8/c:4" : "例如 body/p:12"} /></label>
          </CardContent></Card>)}
        {!zero && <Button className="w-fit" type="button" variant="outline" onClick={()=>{setItems(old=>[...old,{...empty(),key:newRequestId()}]);setDirty(true);}}>添加一项发现</Button>}
        <label className={labelClass}>本篇实际核读方式<select className={inputClass} value={method} onChange={e=>setMethod(e.target.value)} required>
          <option value="">请选择</option>
          <option value="full_text">独立阅读原文</option>
          <option value="workbench_candidates">已用工作台查看候选</option>
          <option value="workbench_empty">已用工作台，该篇没有候选</option>
          <option value="prior_exposure">核读前已接触模型结果</option>
        </select></label>
        <label className={labelClass}>实际核读用时（秒，选填）<Input type="number" min="1" max="604800" value={seconds} onChange={e=>setSeconds(e.target.value)} /></label>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" required checked={finished} onChange={e=>setFinished(e.target.checked)} />已核读本篇正文和结果表</label>
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}{message && <p role="status" className="text-sm">{message}</p>}
        <Button className="w-fit" disabled={!method || !finished || (!zero && items.length===0)}>{busy?"保存中…":"保存本篇核读"}</Button>
      </fieldset></form></div>;
}

export default function BlindReadingApp() {
  const { data, error, loading } = useCuration<Panel>(endpoint);
  const [id,setId] = useState("");
  const [saved,setSaved] = useState<Record<string,Reading>>({});
  const readings={...data?.readings,...saved};
  const selected=data?.papers.find(p=>p.pmid===id);
  return <AppShell title="文献独立核读" description="从英文正文和结果表记录有原文支持的独立发现。请分别记录不同人群、比较组和终点。">
    {data?.simulation && !selected && <Card className="mb-4"><CardHeader><CardTitle>双读者模拟结果</CardTitle></CardHeader>
      <CardContent className="grid gap-2 text-sm">
        <p>{data.simulation.papers} 篇英文论文，每篇交叉登记两次，共完成 {data.simulation.readings} 次模拟核读。</p>
        <p>独立原文组 {data.simulation.full_text} 次。辅助组中，{data.simulation.with_candidates} 次有历史候选，{data.simulation.without_candidates} 次打开后没有候选。</p>
        <p>已核对 {data.simulation.passages} 次段落引文、{data.simulation.cells} 次表格单元格定位。真人耗时和发现召回率待测。</p>
      </CardContent></Card>}
    {data?.practice && <p className="mb-3 text-sm text-muted-foreground">隔离演示账号的核读只用于试用。</p>}
    {error ? <p role="alert">{error}</p> : loading || !data ? <p role="status">正在读取文献清单…</p> : !data.configured ? <p>尚未配置冻结的核读样本。</p> :
      selected ? <ReviewForm key={id} paper={selected} studyId={data.study_id} prior={readings[id]} onBack={()=>setId("")} onSaved={r=>setSaved(prev=>({...prev,[id]:r}))} /> :
        <Card><CardHeader><CardTitle>待核读文献</CardTitle><p className="text-sm text-muted-foreground">本账号已核 {Object.keys(readings).length} / {data.papers.length} 篇</p></CardHeader>
          <CardContent><ul className="divide-y">{data.papers.map(p=><li className="flex flex-wrap items-center justify-between gap-3 py-3" key={p.pmid}>
            <div className="min-w-0 flex-1 basis-64"><p className="text-xs text-muted-foreground">PMID {p.pmid}</p><p lang="en" className="text-sm">{p.title}</p></div>
            <Button variant="outline" onClick={()=>setId(p.pmid)}>{readings[p.pmid]?"查看已核记录":"开始核读"}</Button></li>)}</ul></CardContent></Card>}
  </AppShell>;
}
