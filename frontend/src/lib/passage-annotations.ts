export const EVIDENCE_TYPES = {
  prognostic: "预后", diagnostic: "诊断", treatment_outcome: "治疗结果",
  toxicity: "毒性", mechanism: "机制", other: "其他",
} as const;
export const CHECKED_FIELDS = {
  endpoint: "终点", direction: "方向或显著性", population: "研究人群", comparator: "比较对象",
  value: "数值与单位", entity: "实体原词", standard_id: "标准实体 ID",
} as const;
export type EvidenceType = keyof typeof EVIDENCE_TYPES;
export type CheckedFields = Partial<Record<keyof typeof CHECKED_FIELDS, string>> & { relation?: EvidenceType };
export type Excerpt = { start: number; end: number; quote: string };
export type AnnotationKind = "core_sentence" | "missed_finding" | "coverage" | "retract";
export const ANNOTATION_LABELS: Record<AnnotationKind, string> = {
  core_sentence: "核心句", missed_finding: "人工补录", coverage: "段落核全", retract: "撤销",
};
export type Annotation = {
  id: string; kind: AnnotationKind; actor: string; created_at: string; active: boolean;
  annotation_id: string | null; candidate_id: string | null; statement: string;
  start: number | null; end: number | null; quote: string; fields: CheckedFields;
  evidence_type: EvidenceType | ""; reference_ids: string[];
};
export type PassageAnnotations = {
  passage: { id: string; version_id: string; locator: string; text: string; sha256: string; parser_version: string };
  revision: string | null; annotations: Annotation[]; history: Annotation[];
};
