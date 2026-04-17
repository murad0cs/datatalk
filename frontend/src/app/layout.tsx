import type { Metadata } from 'next';
import './globals.css';

export const metadata: Metadata = {
  title: 'DataTalk — Natural Language Data Intelligence',
  description: 'Ask business questions in plain English, get insights from your data.',
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body className="min-h-screen">{children}</body>
    </html>
  );
}
