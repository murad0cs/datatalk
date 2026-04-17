'use client';

const styles = {
  high: 'text-green-600 bg-green-50',
  medium: 'text-amber-600 bg-amber-50',
  low: 'text-red-600 bg-red-50',
};

const labels = { high: 'High confidence', medium: 'Medium confidence', low: 'Low confidence' };

export default function ConfidenceBadge({ level }: { level: 'high' | 'medium' | 'low' }) {
  return (
    <span className={`text-[10px] font-medium px-2 py-0.5 rounded ${styles[level]}`}>
      {labels[level]}
    </span>
  );
}
