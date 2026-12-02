/**
 * scan.ts — a tiny, dependency-free JavaScript/TypeScript source scanner.
 *
 * The deterministic codemods need to answer three questions about source text:
 *   - where does the bracket that opens at index N close?
 *   - what are the top-level arguments of a call?
 *   - where does an expression (e.g. an object property value) end?
 *
 * It understands strings, template literals (including ${...} nesting) and
 * comments. It does not understand regex literals, so a regex containing an
 * unbalanced bracket can confuse it; callers treat -1 as "leave this alone".
 */

const OPENERS: Record<string, string> = { "(": ")", "[": "]", "{": "}" };
const CLOSERS = new Set([")", "]", "}"]);

/** Skip a string literal starting at `start` (which holds the quote). Returns the index after the closing quote. */
function skipString(text: string, start: number): number {
  const quote = text[start];
  let i = start + 1;
  while (i < text.length) {
    const ch = text[i];
    if (ch === "\\") {
      i += 2;
      continue;
    }
    if (quote === "`" && ch === "$" && text[i + 1] === "{") {
      const close = findClose(text, i + 1);
      if (close === -1) return -1;
      i = close + 1;
      continue;
    }
    if (ch === quote) return i + 1;
    if (ch === "\n" && quote !== "`") return -1;
    i++;
  }
  return -1;
}

/** Skip a comment starting at `start`. Returns the index after it, or `start` if there is no comment. */
function skipComment(text: string, start: number): number {
  if (text[start] !== "/") return start;
  if (text[start + 1] === "/") {
    const end = text.indexOf("\n", start);
    if (end === -1) return text.length;
    return end;
  }
  if (text[start + 1] === "*") {
    const end = text.indexOf("*/", start + 2);
    if (end === -1) return text.length;
    return end + 2;
  }
  return start;
}

/**
 * Given the index of an opening bracket, return the index of its matching
 * closing bracket, or -1 if it cannot be found.
 */
export function findClose(text: string, openIndex: number): number {
  const stack: string[] = [];
  let i = openIndex;
  while (i < text.length) {
    const ch = text[i];

    if (ch === '"' || ch === "'" || ch === "`") {
      const next = skipString(text, i);
      if (next === -1) return -1;
      i = next;
      continue;
    }

    if (ch === "/") {
      const next = skipComment(text, i);
      if (next !== i) {
        i = next;
        continue;
      }
    }

    if (OPENERS[ch]) {
      stack.push(OPENERS[ch]);
    } else if (CLOSERS.has(ch)) {
      const expected = stack.pop();
      if (expected !== ch) return -1;
      if (stack.length === 0) return i;
    }
    i++;
  }
  return -1;
}

export interface Range {
  start: number;
  end: number; // exclusive
}

/**
 * Split the top-level, comma-separated items between an opening bracket at
 * `openIndex` and its closing bracket at `closeIndex`. Ranges are trimmed of
 * surrounding whitespace. A trailing comma does not produce an empty item.
 */
export function splitTopLevel(text: string, openIndex: number, closeIndex: number): Range[] {
  const items: Range[] = [];
  let itemStart = openIndex + 1;
  let i = openIndex + 1;

  while (i < closeIndex) {
    const ch = text[i];

    if (ch === '"' || ch === "'" || ch === "`") {
      const next = skipString(text, i);
      if (next === -1) return [];
      i = next;
      continue;
    }

    if (ch === "/") {
      const next = skipComment(text, i);
      if (next !== i) {
        i = next;
        continue;
      }
    }

    if (OPENERS[ch]) {
      const close = findClose(text, i);
      if (close === -1) return [];
      i = close + 1;
      continue;
    }

    if (ch === ",") {
      items.push({ start: itemStart, end: i });
      itemStart = i + 1;
    }
    i++;
  }
  items.push({ start: itemStart, end: closeIndex });

  const trimmed: Range[] = [];
  for (const item of items) {
    const range = trimRange(text, item);
    if (range.end > range.start) trimmed.push(range);
  }
  return trimmed;
}

/** Shrink a range so it does not start or end with whitespace or comments. */
export function trimRange(text: string, range: Range): Range {
  let start = range.start;
  let end = range.end;
  while (start < end) {
    if (/\s/.test(text[start])) {
      start++;
      continue;
    }
    const afterComment = skipComment(text, start);
    if (afterComment !== start && afterComment <= end) {
      start = afterComment;
      continue;
    }
    break;
  }
  while (end > start && /\s/.test(text[end - 1])) end--;
  return { start, end };
}

/**
 * Find where an expression that starts at `start` ends: the first top-level
 * `,` `;` or unmatched closing bracket. Returns the exclusive end index.
 */
export function findExpressionEnd(text: string, start: number): number {
  let i = start;
  while (i < text.length) {
    const ch = text[i];

    if (ch === '"' || ch === "'" || ch === "`") {
      const next = skipString(text, i);
      if (next === -1) return -1;
      i = next;
      continue;
    }

    if (ch === "/") {
      const next = skipComment(text, i);
      if (next !== i) {
        i = next;
        continue;
      }
    }

    if (OPENERS[ch]) {
      const close = findClose(text, i);
      if (close === -1) return -1;
      i = close + 1;
      continue;
    }

    if (ch === "," || ch === ";" || CLOSERS.has(ch)) return i;
    i++;
  }
  return text.length;
}

/** 1-based line number of a character index. */
export function lineOf(text: string, index: number): number {
  let line = 1;
  for (let i = 0; i < index && i < text.length; i++) {
    if (text[i] === "\n") line++;
  }
  return line;
}

/** Is the index inside a // or /* comment or a string literal? (Cheap check from the start of the line for // only.) */
export function isInLineComment(text: string, index: number): boolean {
  const lineStart = text.lastIndexOf("\n", index - 1) + 1;
  const before = text.slice(lineStart, index);
  const trimmed = before.trimStart();
  return trimmed.startsWith("//") || trimmed.startsWith("*") || trimmed.startsWith("/*");
}

/**
 * If the text at `start` is an object literal `{ ... }`, return the value range
 * of its top-level property `key`, or null.
 */
export function findObjectProperty(text: string, objectStart: number, key: string): Range | null {
  if (text[objectStart] !== "{") return null;
  const close = findClose(text, objectStart);
  if (close === -1) return null;
  const items = splitTopLevel(text, objectStart, close);
  for (const item of items) {
    const itemText = text.slice(item.start, item.end);
    const match = itemText.match(new RegExp(`^["']?${key}["']?\\s*:\\s*`));
    if (match) {
      return { start: item.start + match[0].length, end: item.end };
    }
  }
  return null;
}
