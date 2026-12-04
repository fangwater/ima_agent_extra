import { createClient } from '@connectrpc/connect';
import { createGrpcWebTransport } from '@connectrpc/connect-web';
import { AnalystDbService } from '../gen/analyst_db/v1/analyst_db_pb';

const transport = createGrpcWebTransport({
  baseUrl: window.location.origin,
  useBinaryFormat: true,
});

/**
 * Strongly-typed gRPC-Web client auto-generated from proto/analyst_db/v1/analyst_db.proto.
 * Communicates directly with rust/analyst-db-server via binary Protobuf over gRPC-Web.
 */
export const analystDb = createClient(AnalystDbService, transport);

export function mediaPdfUrl(sha: string): string {
  return `/media/pdf?sha=${encodeURIComponent(sha)}`;
}

export function mediaPageImageUrl(sha: string, page: number, dpi = 144): string {
  return `/media/page-image?sha=${encodeURIComponent(sha)}&page=${page}&dpi=${dpi}`;
}

export function mediaCropImageUrl(
  sha: string,
  page: number,
  bbox: { x0: number; y0: number; x1: number; y1: number },
  dpi = 180,
): string {
  const params = new URLSearchParams({
    sha,
    page: String(page),
    x0: bbox.x0.toFixed(4),
    y0: bbox.y0.toFixed(4),
    x1: bbox.x1.toFixed(4),
    y1: bbox.y1.toFixed(4),
    dpi: String(dpi),
  });
  return `/media/crop-image?${params.toString()}`;
}
