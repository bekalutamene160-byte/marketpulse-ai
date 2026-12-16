/**
 * v10.3 client-side data export (the Prisync/Price2Spy staple the platform
 * lacked): one helper every list page uses to hand the user REAL rows as CSV.
 * The file is built in the browser from the data already on screen — nothing
 * is invented, nothing extra hits the API.
 */

/** Escape one CSV cell: quotes doubled, wrapped when needed. */
function csvCell(value: unknown): string {
  if (value === null || value === undefined) return "";
  const text = typeof value === "string" ? value : String(value);
  if (/[",\n\r]/.test(text)) return `"${text.replaceAll("\"", "\"\"")}"`;
  return text;
}

export interface CsvColumn<T> {
  header: string;
  value: (row: T) => unknown;
}

/**
 * Build + download a UTF-8 CSV (BOM included so Excel opens it cleanly).
 * Returns the row count so the caller can confirm honestly in a toast.
 */
export function downloadCsv<T>(
  filename: string,
  columns: readonly CsvColumn<T>[],
  rows: readonly T[],
): number {
  const header = columns.map((column) => csvCell(column.header)).join(",");
  const body = rows.map((row) => columns.map((column) => csvCell(column.value(row))).join(","));
  const csv = `\uFEFF${[header, ...body].join("\r\n")}\r\n`;
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  return rows.length;
}
