'use client';

import { UnverifiedClaim } from '@/lib/api';

export default function UnverifiedClaimsBadge({ claims }: { claims: UnverifiedClaim[] }) {
  if (!claims || claims.length === 0) return null;
  const raws = claims.map((c) => c.raw);
  return (
    <div
      className="mt-2 text-[11px] px-2.5 py-1.5 rounded-md border text-amber-700 bg-amber-50 border-amber-200"
      title="These numbers appear in the response but couldn't be matched against the query results within 5% tolerance. The agent may have rounded, paraphrased, or fabricated them."
    >
      <span className="font-medium">Unverified against data:</span>
      <span className="ml-1.5 opacity-80">{raws.join(', ')}</span>
    </div>
  );
}
