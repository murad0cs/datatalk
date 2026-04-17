'use client';

import { useState } from 'react';
import { ToolCallRecord } from '@/lib/api';
import { ChevronDown, ChevronRight } from 'lucide-react';

export default function ToolCallTrace({ calls }: { calls: ToolCallRecord[] }) {
  const [open, setOpen] = useState(false);
  if (!calls || calls.length === 0) return null;

  return (
    <div className="mt-2 pt-2 border-t border-gray-200/60">
      <button
        onClick={() => setOpen(!open)}
        className="text-[11px] text-gray-400 hover:text-gray-500 flex items-center gap-1"
      >
        {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
        {calls.length} tool call{calls.length > 1 ? 's' : ''}
      </button>

      {open && (
        <div className="mt-1.5 space-y-1.5 pl-3 border-l border-gray-200">
          {calls.map((c, i) => (
            <div key={i} className="text-[11px]">
              <span className="font-mono text-gray-500">{c.tool}</span>
              {c.purpose && <span className="text-gray-400 ml-1">— {c.purpose}</span>}
              {c.sql && (
                <pre className="bg-gray-900 text-gray-300 p-2 rounded text-[10px] mt-1 overflow-x-auto">{c.sql}</pre>
              )}
              {c.rowCount !== undefined && !c.error && (
                <span className="text-gray-400 block ml-0.5">{c.rowCount} rows</span>
              )}
              {c.error && <span className="text-red-400 block">{c.error}</span>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
