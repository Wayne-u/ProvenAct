import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "ProvenAct · 本地知识库",
  description: "Local-first private knowledge base with grounded answers and traceable sources.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="zh-CN">
      <body>{children}</body>
    </html>
  );
}
