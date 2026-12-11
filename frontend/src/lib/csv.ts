/**
 * CSV export (Phase 15, v9.0) — one honest, dependency-free util.
 *
 * Every research page gets a "Download CSV" action because that is the
 * feature every commercial competitor shares (Prisync, Price2Spy, the VoC
 * tools): the owner can hand the raw evidence to a hiring manager or a
 * spreadsheet. The CSV is generated client-side from the rows ALREADY loaded
 * from the API — no new endpoint, no invented data. A UTF-8 BOM is prepended
 * so Excel opens Ethiopian/UTF-8 text correctly.
 */

function csvCell(value: unknown): string {
  if (value === null || value === undefined) return "";
  if (typeof value !== "string" && typeof value !== "number" && typeof value !== "boolean") {
    // JSONB objects/arrays are not flattened into cells; render as JSON so the
    // export stays lossless and never shows "[object Object]".
    return JSON.stringify(value);
  }
  const text = String(value);
  if (/[",\n\r]/.test(text)) {
    return `"${text.replaceAll("\"", "\"\"")}"`;
  }
  return text;
}

export function downloadCsv(
  filename: string,
  headers: string[],
  rows: Array<Array<unknown>>,
): void {
  const lines = [headers.map(csvCell).join(",")];
  for (const row of rows) {
    lines.push(row.map(csvCell).join(","));
  }
  const blob = new Blob(["\uFEFF" + lines.join("\r\n") + "\r\n"], {
    type: "text/csv;charset=utf-8",
  });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => { URL.revokeObjectURL(url); }, 1_000);
}

/** Download a generated plain-text/Markdown report from already-loaded evidence. */
export function downloadText(filename: string, content: string, mimeType = "text/markdown;charset=utf-8"): void {
  const blob = new Blob(["\uFEFF", content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => { URL.revokeObjectURL(url); }, 1_000);
}
