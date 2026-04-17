'use client';

import { CorrectionResult } from '@/lib/api';

const styles: Record<CorrectionResult['status'], string> = {
  verified: 'text-green-700 bg-green-50 border-green-200',
  accepted: 'text-blue-700 bg-blue-50 border-blue-200',
  rejected: 'text-red-700 bg-red-50 border-red-200',
};

const labels: Record<CorrectionResult['status'], string> = {
  verified: 'Correction verified against DB',
  accepted: 'Correction noted',
  rejected: 'Correction rejected',
};

export default function CorrectionBadge({ correction }: { correction: CorrectionResult }) {
  return (
    <div
      className={`mt-2 text-[11px] px-2.5 py-1.5 rounded-md border ${styles[correction.status]}`}
      title={correction.reason}
    >
      <span className="font-medium">{labels[correction.status]}</span>
      <span className="ml-1.5 opacity-80">— {correction.reason}</span>
    </div>
  );
}
