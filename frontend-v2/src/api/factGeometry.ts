export interface FactGeometryIdentity {
  pdfSha256: string;
  runId: string;
  itemId: string;
}

export interface FactGeometrySupplement {
  sidecar_version: string;
  pdf_sha256: string;
  run_id: string;
  item_id: string;
  original_review: {
    review_status: 'code_validated' | 'verified';
    review_reason: string | null;
    evidence_sha256: string;
    scope: 'original_claim_and_original_evidence';
  };
  supplement: {
    status: 'deterministic_geometry_reproduced';
    review_status: 'not_independently_reviewed';
    inherits_original_review: false;
    rule_version: string;
    proof: {
      outcome: 'geometry_reproducible';
      rule: string;
      evidence: {
        source_kind: string;
        page_number: number;
        block_ids: string[];
        bboxes: [number, number, number, number][];
        matched_text: string;
      };
    };
  };
  production_admission: false;
}

export async function fetchFactGeometry(
  identity: FactGeometryIdentity,
  signal?: AbortSignal,
): Promise<FactGeometrySupplement | null> {
  const params = new URLSearchParams({
    pdf_sha256: identity.pdfSha256,
    run_id: identity.runId,
    item_id: identity.itemId,
  });
  const response = await fetch(`/api/report-fact-geometry?${params}`, { cache: 'no-store', signal });
  if (response.status === 404) {
    return null;
  }
  if (!response.ok) {
    throw new Error(`Fact geometry lookup failed (${response.status})`);
  }
  return response.json();
}
