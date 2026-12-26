/**
 * 来源的页码文字，与后端 `format_pages` 同一规则：有印刷页码写印刷页码，
 * 没有时标明是 PDF 页序，避免被当成书刊页码。
 */
export function pageText(pages?: number[], labels?: string[]): string {
  const page = pages?.[0];
  if (page == null) return "";
  const label = labels?.[0];
  return label ? `p.${label}` : `PDF p.${page}`;
}
