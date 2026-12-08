// CSV helpers for client-side exports (no server round-trip needed).

// Escape one CSV field per RFC 4180: wrap it in double quotes when it contains a
// comma, quote or line break, and double any embedded quotes.
// Text starting with =, +, -, @, tab or CR gets a leading apostrophe so spreadsheet
// apps treat it as text instead of evaluating it as a formula (CSV injection).
// Numbers are written as-is, so negative values are not affected by that guard.
const escapeField = (value) => {
  if (value === null || value === undefined) return ''
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : ''
  let text = String(value)
  if (/^[=+\-@\t\r]/.test(text)) text = `'${text}`
  if (/[",\r\n]/.test(text)) text = `"${text.replace(/"/g, '""')}"`
  return text
}

/**
 * Build CSV text from a list of rows.
 * @param {Array<Object>} rows
 * @param {Array<{header: string, value: (row: Object) => string|number}>} columns
 * @returns {string} CSV with a header line, CRLF line endings and a trailing newline
 */
export function toCsv(rows, columns) {
  const lines = [columns.map((col) => escapeField(col.header)).join(',')]
  for (const row of rows) {
    lines.push(columns.map((col) => escapeField(col.value(row))).join(','))
  }
  return lines.join('\r\n') + '\r\n'
}

/**
 * Trigger a browser download of CSV text.
 * A UTF-8 byte order mark is prepended so Excel detects the encoding and shows
 * non-ASCII text (e.g. Japanese item names and headers) correctly.
 */
export function downloadCsv(filename, csvText) {
  const blob = new Blob(['﻿' + csvText], { type: 'text/csv;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  // Revoke on the next tick: some browsers (Firefox) cancel the download if the
  // object URL is revoked synchronously right after click().
  setTimeout(() => URL.revokeObjectURL(url), 0)
}
