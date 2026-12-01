import { newRequestId } from "@/lib/review-request";
import { useRef, useState, type FormEvent } from "react";
import { Highlighter, X } from "lucide-react";

import { ErrorMessage } from "@/components/curation/Common";
import { AnnotationSource } from "@/components/knowledge/AnnotationSource";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Field, FieldGroup, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectGroup, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from "@/components/ui/sheet";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { curation, date, useCuration, type Session } from "@/lib/curation";
import { useUnsavedChanges } from "@/lib/navigation";
import {
  ANNOTATION_LABELS, CHECKED_FIELDS, EVIDENCE_TYPES,
  type Annotation, type AnnotationKind, type CheckedFields, type EvidenceType, type Excerpt, type PassageAnnotations,
} from "@/lib/passage-annotations";

type Props = { passageId: string; candidateId?: string; candidateStatement?: string; candidateAnchor?: Excerpt; title?: string };
type Mode = Exclude<AnnotationKind, "retract">;

function TypeSelect({ value, onChange, optional }: {
  value: EvidenceType | ""; onChange: (s: EvidenceType | "") => void; optional?: boolean;
}) {
  return <Field><FieldLabel htmlFor="annotation-evidence-type">{optional ? "已核对的证据类型（选填）" : "核全的证据类型"}</FieldLabel>
    <Select value={value || (optional ? "unset" : "")} onValueChange={v => onChange(v === "unset" ? "" : v as EvidenceType)}>
      <SelectTrigger id="annotation-evidence-type" className="w-full"><SelectValue placeholder="选择一种证据类型" /></SelectTrigger>
      <SelectContent><SelectGroup>
        {optional && <SelectItem value="unset">未核对类型</SelectItem>}
        {Object.entries(EVIDENCE_TYPES).map(([key, label]) => <SelectItem key={key} value={key}>{label}</SelectItem>)}
      </SelectGroup></SelectContent>
    </Select>
  </Field>;
}

function Entry({ annotation, onLocate, onRetract }: {
  annotation: Annotation; onLocate: (s: Excerpt) => void; onRetract?: () => void;
}) {
  const a = annotation;
  return <li className="flex min-w-0 flex-col gap-1 py-3">
    <div className="flex flex-wrap items-center gap-2">
      <Badge variant="outline">{ANNOTATION_LABELS[a.kind]}</Badge>
      {a.fields.relation && <Badge variant="secondary">{EVIDENCE_TYPES[a.fields.relation]}</Badge>}
      <span className="text-xs text-muted-foreground">{a.actor} · {date(a.created_at)}</span>
    </div>
    {a.quote && <blockquote lang="en" className="whitespace-pre-wrap break-words text-sm/relaxed">{a.quote}</blockquote>}
    {a.statement && <p className="whitespace-pre-wrap break-words">{a.statement}</p>}
    {a.kind === "coverage" && <p>{a.evidence_type && EVIDENCE_TYPES[a.evidence_type]} · 本段已核全，共 {a.reference_ids.length} 条已核发现</p>}
    {Object.entries(CHECKED_FIELDS).map(([key, label]) => {
      const value = a.fields[key as keyof typeof CHECKED_FIELDS];
      return value ? <p key={key} className="break-words text-muted-foreground">{label}　{value}</p> : null;
    })}
    <div className="flex flex-wrap gap-2">
      {a.start != null && a.end != null && <Button type="button" variant="link" size="sm" onClick={() => onLocate({ start: a.start!, end: a.end!, quote: a.quote })}>定位原句</Button>}
      {a.candidate_id && <Button variant="link" size="sm" asChild><a href={`/knowledge/facts/?fact=${encodeURIComponent(a.candidate_id)}`}>查看关联的候选结论</a></Button>}
      {onRetract && <Button type="button" variant="link" size="sm" onClick={onRetract}>撤销此标注</Button>}
    </div>
  </li>;
}

function preciseExcerpt(anchor: Excerpt | undefined, text: string | undefined): Excerpt | null {
  if (!anchor || !text || !anchor.quote.trim()) return null;
  const chars = Array.from(text);
  const { start, end, quote } = anchor;
  if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end <= start || end > chars.length || end - start === chars.length) return null;
  return chars.slice(start, end).join("") === quote ? { start, end, quote } : null;
}

function AnnotationSheet({ passageId, candidateId, candidateStatement, candidateAnchor, title, onClose }: Props & { onClose: () => void }) {
  const path = `knowledge/passages/${encodeURIComponent(passageId)}/annotations/`;
  const read = useCuration<PassageAnnotations>(path);
  const session = useCuration<Session>("session/");
  const [latest, setLatest] = useState<PassageAnnotations | null>(null);
  const data = latest ?? read.data;
  const [mode, setMode] = useState<Mode>("core_sentence");
  const [selected, setSelected] = useState<Excerpt | null>(null);
  const candidate = mode === "core_sentence" && candidateId && !selected ? preciseExcerpt(candidateAnchor, data?.passage.text) : null;
  const [selectionEdited, setSelectionEdited] = useState(false);
  const [statement, setStatement] = useState("");
  const [fields, setFields] = useState<CheckedFields>({});
  const [coverageType, setCoverageType] = useState<EvidenceType | "">("");
  const [ack, setAck] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [success, setSuccess] = useState("");
  const request = useRef({ signature: "", id: "" });
  const formStart = useRef<HTMLDivElement>(null);
  const canReview = Boolean(session.data?.can_review);
  const coverageRefs = data?.annotations.filter(r => r.fields.relation === coverageType && (r.kind === "core_sentence" || r.kind === "missed_finding")) ?? [];
  const agreement = coverageType ? [data?.revision, coverageType].join(":") : "";
  const standardIdNeedsEntity = Boolean(fields.standard_id?.trim() && !fields.entity?.trim());
  const ready = mode === "coverage" ? Boolean(agreement && ack === agreement) : Boolean(selected && !standardIdNeedsEntity && (mode !== "missed_finding" || statement.trim()));
  const dirty = Boolean(selectionEdited || statement || ack || Object.values(fields).some(Boolean));
  useUnsavedChanges(canReview && (dirty || busy), "当前段落有未保存的人工标注。");

  function close() {
    if (!busy && (!canReview || !dirty || window.confirm("放弃当前未保存的标注？"))) onClose();
  }
  async function save(payload: Record<string, unknown>) {
    if (!data || !canReview || busy) return false;
    const body = { ...payload, version_id: data.passage.version_id, passage_sha256: data.passage.sha256, previous_revision: data.revision };
    const signature = JSON.stringify(body);
    if (request.current.signature !== signature) request.current = { signature, id: newRequestId() };
    setBusy(true); setSuccess(""); setError("");
    try {
      const response = await curation<PassageAnnotations>(path, { method: "POST", body: JSON.stringify({ ...body, request_id: request.current.id }) });
      setLatest(response);
      setAck("");
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : "标注保存失败。");
      return false;
    } finally { setBusy(false); }
  }
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    const values = Object.fromEntries(Object.entries(fields).map(([k, v]) => [k, v?.trim()]).filter(([, v]) => v));
    const payload = mode === "coverage"
      ? { kind: mode, evidence_type: coverageType, reference_ids: coverageRefs.map(r => r.id) }
      : { kind: mode, ...selected, fields: values, ...(mode === "missed_finding" ? { statement: statement.trim() } : candidateId ? { candidate_id: candidateId } : {}) };
    if (!await save(payload)) return;
    setSelected(null); setSelectionEdited(false); setFields({}); setStatement(""); setSuccess(`已保存 · ${ANNOTATION_LABELS[mode]}`);
  }
  async function retract(id: string) {
    if (!window.confirm("撤销这条人工标注？原始核对记录将保留。")) return;
    if (await save({ kind: "retract", annotation_id: id })) setSuccess("标注已撤销。");
  }
  function locate(span: Excerpt) {
    setSelected(span);
    setSelectionEdited(false);
    formStart.current?.scrollIntoView({ block: "start" });
  }
  return <Sheet open onOpenChange={open => { if (!open) close(); }}>
    <SheetContent showCloseButton={false} className="gap-0 data-[side=right]:w-full data-[side=right]:sm:max-w-3xl">
      <SheetHeader className="border-b">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <SheetTitle>原文标注与补录</SheetTitle>
          <Button type="button" aria-label="关闭原文标注" size="icon-sm" variant="ghost" disabled={busy} onClick={close}><X /></Button>
        </div>
        <SheetDescription>{title || data?.passage.locator || "按原文段落保存人工核读范围。"}</SheetDescription>
      </SheetHeader>
      <div className="flex min-h-0 flex-col gap-5 overflow-y-auto p-5 sm:p-6">
        <ErrorMessage error={read.error || session.error} />
        {!data && read.loading && <Skeleton className="h-28"/>}
        {data && <>
          <div ref={formStart}><AnnotationSource text={data.passage.text} locator={data.passage.locator} annotations={data.annotations}
            selected={selected} candidate={candidate} editable={canReview && !busy && mode !== "coverage"} onSelect={span => { setSelected(span); setSelectionEdited(true); }} /></div>
          {canReview && <form onSubmit={submit}><fieldset disabled={busy} className="min-w-0"><FieldGroup>
            <Field><FieldLabel htmlFor="annotation-mode">核读操作</FieldLabel>
              <Select value={mode} onValueChange={v => { setMode(v as Mode); setSuccess(""); setAck(""); }}>
                <SelectTrigger id="annotation-mode" className="w-full"><SelectValue/></SelectTrigger>
                <SelectContent><SelectGroup>
                  <SelectItem value="core_sentence">标出核心句</SelectItem>
                  <SelectItem value="missed_finding">补录漏掉的发现</SelectItem>
                  <SelectItem value="coverage">确认本段某类发现已找全</SelectItem>
                </SelectGroup></SelectContent>
              </Select>
            </Field>
            {mode === "core_sentence" && candidateStatement && <p className="break-words text-muted-foreground">关联候选　{candidateStatement}</p>}
            {mode === "coverage" ? <>
              <TypeSelect value={coverageType} onChange={value => { setCoverageType(value); setAck(""); }} />
              {coverageType && <>
                <p>本段已归入“{EVIDENCE_TYPES[coverageType]}”的参照共 {coverageRefs.length} 条。</p>
                {coverageRefs.length > 0 && <ul className="list-disc pl-5">{coverageRefs.map(a => <li className="break-words" key={a.id}>{a.statement || a.quote}</li>)}</ul>}
                <Field orientation="horizontal"><Checkbox id="annotation-complete" checked={ack === agreement} onCheckedChange={v => setAck(v === true ? agreement : "")}/>
                  <FieldLabel htmlFor="annotation-complete">{coverageRefs.length ? "已逐句核读，此类型的发现已全部列出" : "已逐句核读，确认本段没有此类型的发现"}</FieldLabel>
                </Field>
              </>}
            </> : <>
              {mode === "missed_finding" && <Field><FieldLabel htmlFor="annotation-statement">补录的完整发现</FieldLabel>
                <Textarea id="annotation-statement" required value={statement} onChange={e => setStatement(e.target.value)} maxLength={10000} />
              </Field>}
              <TypeSelect optional value={fields.relation || ""} onChange={v => setFields(prev => ({ ...prev, relation: v || undefined }))}/>
              <details><summary className="cursor-pointer">补充实际核过的字段</summary><FieldGroup className="mt-3 grid gap-3 sm:grid-cols-2">
                {Object.entries(CHECKED_FIELDS).map(([k, label]) => {
                  const key = k as keyof typeof CHECKED_FIELDS;
                  return <Field key={k}><FieldLabel htmlFor={`annotation-${k}`}>{label}</FieldLabel>
                    <Input id={`annotation-${k}`} maxLength={10000} value={fields[key] || ""} onChange={e => setFields(prev => ({ ...prev, [key]: e.target.value }))} /></Field>;
                })}
              </FieldGroup></details>
              {standardIdNeedsEntity && <p className="text-destructive">请同时填写这个标准 ID 对应的实体原词。</p>}
            </>}
            <div className="flex flex-wrap items-center gap-3">
              <Button type="submit" size="sm" disabled={busy || !ready}>{busy ? "保存中…" : mode === "coverage" ? "保存核全记录" : mode === "missed_finding" ? "保存补录发现" : "保存核心句"}</Button>
              <span className="text-muted-foreground">核读人　{session.data?.username}</span>
            </div>
          </FieldGroup></fieldset></form>}
          {success && <p role="status">{success}</p>}
          <ErrorMessage error={error}/>
          {error && <Button variant="outline" size="sm" className="self-start" onClick={() => { setError(""); setLatest(null); setAck(""); read.refresh(); }}>重新读取段落记录</Button>}
          <Separator/>
          <section aria-label="本段人工参考"><h3 className="font-medium">本段人工参考（{data.annotations.length}）</h3>
            {data.annotations.length ? <ul className="divide-y">{data.annotations.map(a => <Entry key={a.id} annotation={a}
              onLocate={locate} onRetract={canReview && !busy ? () => void retract(a.id) : undefined}/>)}</ul> : <p className="mt-2 text-muted-foreground">本段尚无人工标注。</p>}
            {!!data.history.length && <details className="mt-3"><summary className="cursor-pointer">具名操作历史（{data.history.length}）</summary>
              <ol className="mt-2 flex flex-col gap-3">{data.history.map(a => <li key={a.id}>
                <div>{date(a.created_at)} · {a.actor} · {ANNOTATION_LABELS[a.kind]}{!a.active && a.kind !== "retract" ? " · 已失效" : ""}</div>
                {a.evidence_type && <p className="text-muted-foreground">{EVIDENCE_TYPES[a.evidence_type]}</p>}
                {(a.statement || a.quote) && <p className="whitespace-pre-wrap break-words text-muted-foreground">{a.statement || a.quote}</p>}
              </li>)}</ol>
            </details>}
          </section>
        </>}
      </div>
    </SheetContent>
  </Sheet>;
}

export function PassageAnnotation({ onClose, ...props }: Props & { onClose?: () => void }) {
  const [open, setOpen] = useState(false);
  return <>
    <Button type="button" variant="outline" size="sm" className="self-start" onClick={() => setOpen(true)}>
      <Highlighter data-icon="inline-start"/>标核心句 / 补录发现
    </Button>
    {open && <AnnotationSheet key={props.passageId} {...props} onClose={() => { setOpen(false); onClose?.(); }}/>}
  </>;
}
