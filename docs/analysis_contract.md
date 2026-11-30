# Analysis contract 1.0

All paths are project-relative POSIX paths resolving beneath the physical NVMe project root. Source bytes are immutable. Preparation is implemented by `agent.prepare.prepare_document`; storage merges a prepared document with one analysis sidecar. Unknown fields are audit metadata, never SQL or executable instructions.

## Preparation

`{schema_version:'1.0',sha256,pdf_path,parser_version,parse_key,page_count,reports:[{source_media_id,title}],pages:[...]}`. Each page has `page_number` (physical, 1-based), `width,height` (display points), `rotation,text,blocks:[{id,text,bbox}],text_path,page_pdf_path,image_path,image_sha256,assets:[{path,sha256,kind}],status:'native_text'|'ocr_required',ocr_status:'not_run',visual_review_status:'pending'`.

All bounding boxes are `[x0,y0,x1,y1]`, finite numbers, `0<=x0<x1<=1`, `0<=y0<y1<=1`, relative to the rotation-corrected display page, origin top-left. Whole-page visual evidence may use `[0,0,1,1]` when more precise localization is unavailable; it must be disclosed in open items.

## Analysis sidecar

Required: `schema_version,sha256,provenance,status,page_coverage,evidence,claims,summary,charts`. `status` is `partial|complete`; complete requires every page explicitly reviewed with no unresolved essential content. Native extraction alone is never complete.

`provenance`: `{mode:'agent_assisted'|'api'|'codex_cli',extractor_model,reviewer_model,prompt_version,reviewer_record:{status:'pending'|'reviewed',reviewer,reviewed_claim_ids:[],notes:[]}}`. Noninteractive CLI results use `codex_cli` and record each stage requested model, returned model (null when unreported), and usage. Session-assisted results must say `agent_assisted`; reviewer model configuration alone does not imply an executed review. No keys, authentication details, signed URLs, prompts containing secrets or hidden configuration are allowed.

`page_coverage`: one object per physical page: `{page_number,status:'reviewed'|'partial'|'not_reviewed',region_types:[],open_items:[]}`. Region types are descriptive strings; chart completeness is a separate claim from page registration.

`evidence`: `{id,page_number,bbox,quote,method:'native_text'|'visual',image_path?,image_sha256?}`. 新模型提取用确切 `block_id` 引用 prepared 页内文字块，由代码逐字复制该块全文与 bbox，保存 `quote_resolution=exact_native_block_v1`；未知 block ID 直接拒绝，不做模糊文本匹配。旧会话 sidecar 仍接受独立核对过的逐字引用。Native quote is nonempty and must match the corresponding page text after whitespace normalization. Visual evidence requires the prepared page image path and SHA. Visual quote is a human-readable description/readout, not claimed native OCR text.

`claims`: `{id,kind:'observation'|'estimate'|'forecast'|'viewpoint'|'event'|'derived_inference',text,evidence_ids:[],status:'candidate'|'review_required'|'verified',value?,unit?,period_start?,period_end?,scope?,metric?,source?,dimensions?}`. Numeric `value` is a decimal string; `unit,metric,source,scope` are strings or null (no invented national scope). Period fields are ISO dates or null. `dimensions` is an object with explicit values. Missing unit/time/scope retains a candidate. `verified` means checked against the source; it does not automatically promote a claim to a comparable fundamentals series. Inferences include their derivation and inputs as metadata.

`summary`: `{title,topics:[],points:[{text,evidence_ids:[],claim_ids:[]}],risks:[{text,evidence_ids:[]}],open_items:[]}`. Each point/risk needs an existing evidence ID or existing verified claim. Summary points do not introduce new numeric values without corresponding claims. Source views and model synthesis are identified in item metadata when needed.

`charts`: `{id,page_number,bbox,evidence_ids:[],title,series:[],unit,interpretation,numeric_status:'exact_labels'|'qualitative_only'|'digitized_estimate'|'unreadable'|'review_required'}`. Series may be semantic descriptors with axis, unit, commodity, source and time coverage. No synthetic curve points. Optional `fundamentals_candidates` preserves mapping suggestions; promotion uses the separate fundamentals workflow.

## Minimal legal sidecar shape

This is a **shape example**, not real market analysis. The IDs, hash and quote must be replaced with actual prepared evidence before ingestion.

```json
{
  "schema_version": "1.0",
  "sha256": "<actual prepared SHA-256>",
  "provenance": {"mode": "agent_assisted", "extractor_model": "gpt-6.1-terra", "reviewer_model": "gpt-6.1-sol", "prompt_version": "1.0", "reviewer_record": {"status": "pending", "reviewer": "gpt-6.1-sol", "reviewed_claim_ids": [], "notes": []}},
  "status": "partial",
  "page_coverage": [{"page_number": 1, "status": "partial", "region_types": ["text"], "open_items": ["Visual review pending"]}],
  "evidence": [{"id": "e1", "page_number": 1, "bbox": [0,0,1,1], "quote": "<actual native source substring>", "method": "native_text"}],
  "claims": [{"id": "c1", "kind": "viewpoint", "text": "<source-supported statement>", "evidence_ids": ["e1"], "status": "candidate"}],
  "summary": {"title": "<actual title>", "topics": [], "points": [{"text": "<source-supported statement>", "evidence_ids": ["e1"], "claim_ids": []}], "risks": [], "open_items": ["Visual review pending"]},
  "charts": [],
  "fundamentals_candidates": []
}
```
