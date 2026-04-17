'use client';

import { useState, useEffect } from 'react';
import {
  BarChart, Bar, LineChart, Line, PieChart, Pie, AreaChart, Area,
  ScatterChart, Scatter,
  XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer, Cell,
} from 'recharts';
import { Visualization } from '@/lib/api';

const COLORS = ['#3b82f6', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6', '#ec4899', '#06b6d4', '#f97316'];

function fmtLabel(v: any): string {
  if (typeof v !== 'string') return String(v);
  if (/^\d{4}-\d{2}-\d{2}/.test(v)) {
    const d = new Date(v);
    if (!isNaN(d.getTime())) return d.toLocaleDateString('en-US', { month: 'short', year: 'numeric' });
  }
  return v.length > 25 ? v.slice(0, 23) + '...' : v;
}

function fmtNum(v: any): string {
  const n = Number(v);
  if (isNaN(n)) return String(v);
  if (n >= 1e6) return `${(n / 1e6).toFixed(1)}M`;
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
  return n.toLocaleString();
}

export default function DataChart({ viz }: { viz: Visualization }) {
  const [mounted, setMounted] = useState(false);
  useEffect(() => { setMounted(true); }, []);

  const { chart_type, title, x_key: rawXKey, y_keys, insight } = viz;
  let { data } = viz;
  if (!data || data.length === 0) return null;

  // When LLM returns separate year+month columns, combine into readable date labels
  let x_key = rawXKey;
  const MONTH_NAMES = ['', 'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  if (data.length > 0 && 'year' in data[0] && 'month' in data[0]) {
    data = data.map((row: any) => ({
      ...row,
      _date_label: `${MONTH_NAMES[Math.round(Number(row.month))] || row.month} ${Math.round(Number(row.year))}`,
    }));
    x_key = '_date_label';
  } else if (data.length > 0 && 'year' in data[0] && x_key === 'year') {
    data = data.map((row: any) => ({ ...row, year: String(Math.round(Number(row.year))) }));
  }

  if (!mounted) return (
    <div className="border border-gray-200 rounded-lg p-4 my-3 bg-white">
      <p className="text-xs font-medium text-gray-500 mb-3">{title}</p>
      <div style={{ width: '100%', height: 260 }} />
    </div>
  );

  const xProps: any = {
    dataKey: x_key, tick: { fontSize: 11, fill: '#9ca3af' }, tickFormatter: fmtLabel,
    angle: data.length > 6 ? -30 : 0, textAnchor: data.length > 6 ? 'end' : 'middle',
    height: data.length > 6 ? 65 : 35, axisLine: { stroke: '#e5e7eb' }, tickLine: false,
  };
  const yProps: any = {
    tick: { fontSize: 11, fill: '#9ca3af' }, tickFormatter: fmtNum, axisLine: false, tickLine: false,
  };
  const grid = <CartesianGrid strokeDasharray="3 3" stroke="#f3f4f6" vertical={false} />;
  const tip = <Tooltip formatter={(v: any) => fmtNum(v)} contentStyle={{ fontSize: 12, borderRadius: 8, border: '1px solid #e5e7eb' }} />;

  const chart = () => {
    switch (chart_type) {
      case 'bar': return (
        <BarChart data={data}>{grid}<XAxis {...xProps}/><YAxis {...yProps}/>{tip}
          {y_keys.map((k, i) => <Bar key={k} dataKey={k} fill={COLORS[i % 8]} radius={[4, 4, 0, 0]} />)}
        </BarChart>
      );
      case 'line': return (
        <LineChart data={data}>{grid}<XAxis {...xProps}/><YAxis {...yProps}/>{tip}
          {y_keys.map((k, i) => <Line key={k} type="monotone" dataKey={k} stroke={COLORS[i % 8]} strokeWidth={2} dot={{ r: 2.5 }} />)}
        </LineChart>
      );
      case 'area': return (
        <AreaChart data={data}>{grid}<XAxis {...xProps}/><YAxis {...yProps}/>{tip}
          {y_keys.map((k, i) => <Area key={k} type="monotone" dataKey={k} fill={COLORS[i % 8]} stroke={COLORS[i % 8]} fillOpacity={0.1} strokeWidth={2} />)}
        </AreaChart>
      );
      case 'pie': return (
        <PieChart>{tip}
          <Pie data={data} dataKey={y_keys[0]} nameKey={x_key} cx="50%" cy="50%" outerRadius={95} innerRadius={35}
            label={({ name, percent }) => `${fmtLabel(name)}: ${(percent * 100).toFixed(0)}%`}
            labelLine={{ strokeWidth: 1 }} stroke="#fff" strokeWidth={2}>
            {data.map((_, i) => <Cell key={i} fill={COLORS[i % 8]} />)}
          </Pie>
        </PieChart>
      );
      case 'scatter': return (
        <ScatterChart>{grid}<XAxis {...xProps} type="category"/><YAxis {...yProps} type="number" dataKey={y_keys[0]}/>{tip}
          <Scatter data={data} fill={COLORS[0]}>
            {data.map((_, i) => <Cell key={i} fill={COLORS[i % 8]} />)}
          </Scatter>
        </ScatterChart>
      );
      default: return null;
    }
  };

  const rendered = chart();
  if (!rendered) return null;

  return (
    <div className="border border-gray-200 rounded-lg p-4 my-3 bg-white">
      <p className="text-xs font-medium text-gray-500 mb-3">{title}</p>
      <ResponsiveContainer width="100%" height={260}>{rendered}</ResponsiveContainer>
      {insight && <p className="text-[11px] text-gray-400 mt-2 pt-2 border-t border-gray-100">{insight}</p>}
    </div>
  );
}
