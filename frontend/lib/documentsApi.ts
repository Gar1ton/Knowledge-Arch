import { apiFetch } from "@/lib/api";

/** 删除一篇本地论文（原文件副本、分块、向量、笔记）。Zotero 来的后端会拒绝，要在 Zotero 里删。 */
export async function deleteDocument(docId: string): Promise<void> {
  // 要清图谱和向量，比普通接口慢。
  await apiFetch(`/api/documents/${encodeURIComponent(docId)}`, { method: "DELETE", timeoutMs: 60_000 });
}
