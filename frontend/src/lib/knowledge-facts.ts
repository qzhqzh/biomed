import type { KnowledgeArticle, KnowledgePage } from "@/lib/knowledge-candidates";

export const REVIEW_STATES = {
  pending: "待核读",
  confirmed: "已确认",
  revised: "已修订",
  rejected: "已驳回",
} as const;

export type ReviewState = keyof typeof REVIEW_STATES;
export type Decision = Exclude<ReviewState, "pending">;

export type FactReview = {
  id: string;
  decision: Decision;
  actor: string;
  reason: string;
  revision: string;
  created_at: string;
};

export type LiteratureFact = {
  id: string;
  group_id: string;
  article: KnowledgeArticle;
  source_run: string;
  tier: "broad" | "strict";
  statement: string;
  relation: string;
  observed_feature?: string | null;
  direction?: string | null;
  significance?: string | null;
  population: string | null;
  treatment: string | null;
  comparator: string | null;
  conditions: string[];
  scope: string | null;
  results: { measure?: string; group?: string; value?: string | number }[];
  member_count: number;
  same_passage_count: number;
  source_locator: string;
  review_status: ReviewState;
  source_review_blocked: boolean;
  current_revision?: string | null;
  latest_review: FactReview | null;
};

export function tierLabel(item: LiteratureFact) {
  if (item.tier !== "strict") return "一级 · 文献事实";
  if (item.source_review_blocked || item.current_revision || item.latest_review?.revision || item.review_status === "rejected") return "原始记录 · 离线通过";
  return "二级 · 离线兼容";
}

export type FactDetail = LiteratureFact & {
  sources: { locator: string; quote: string; text: string; start: number; end: number; passage_id: string }[];
  members: { id: string; group_id: string; human_status: string; publication_status: string; ai_status: string }[];
  related: Pick<LiteratureFact, "id" | "group_id" | "statement" | "review_status" | "results" | "population">[];
  reviews: FactReview[];
  target_reason: string;
  payload_download_url: string | null;
};

export type FactList = KnowledgePage<LiteratureFact> & {
  source_run: string;
  runs: string[];
  summary: { candidates: number; broad: number; strict: number; merged: number };
};

export type IncompletePapers = {
  count: number;
  next_page: number | null;
  results: { pmid: string; title: string; batch_id: string; reason: string; source_url: string; passage_count: number | null }[];
};
