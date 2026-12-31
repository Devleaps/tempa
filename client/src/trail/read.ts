// Reading a transcript that its harness is still writing: complete lines only, from where the last read stopped,
// a bounded piece at a time. Notices when the file under the path is no longer the one that was read.
import { createHash } from "node:crypto";
import { closeSync, fstatSync, openSync, readSync } from "node:fs";

import type { Stream } from "./store.js";

/**
 * The most transcript one part carries, before redaction. Below the smallest limit tempa-api can be set to
 * (4 MiB): redaction can make text a little longer.
 */
export const PART_BYTES = 3.5 * 1024 * 1024;
const TAIL_BYTES = 1024;
const NEWLINE = 0x0a;

export type Piece =
  /** Complete lines. */
  | { lines: string[]; bytes: number; stream: Stream }
  /** One line longer than a part may be: only its size. */
  | { tooLong: number; stream: Stream };

function read(fd: number, from: number, length: number): Buffer {
  const buffer = Buffer.alloc(length);
  let filled = 0;
  while (filled < length) {
    const count = readSync(fd, buffer, filled, length - filled, from + filled);
    if (!count) break;
    filled += count;
  }
  return buffer.subarray(0, filled);
}

const sha = (data: Buffer) => createHash("sha256").update(data).digest("hex");

/** A position in the file with the fingerprint of what is before it. */
function streamAt(fd: number, offset: number): Stream {
  const tail = read(fd, Math.max(0, offset - TAIL_BYTES), Math.min(offset, TAIL_BYTES));
  return { offset, tail: sha(tail), tail_bytes: tail.length };
}

/** Whether what is before the stream's offset is still what was read. */
function same(fd: number, size: number, stream: Stream): boolean {
  if (size < stream.offset) return false;
  return sha(read(fd, stream.offset - stream.tail_bytes, stream.tail_bytes)) === stream.tail;
}

/** The end of the line at `from`, exclusive of its newline; -1 when it is not there before `end`. */
function lineEnd(fd: number, from: number, end: number): number {
  for (let at = from; at < end; at += PART_BYTES) {
    const found = read(fd, at, Math.min(PART_BYTES, end - at)).indexOf(NEWLINE);
    if (found >= 0) return at + found;
  }
  return -1;
}

/** The end of the last complete line before `end`: where the next line starts. */
function completeUntil(fd: number, end: number): number {
  for (let to = end; to > 0;) {
    const from = Math.max(0, to - PART_BYTES);
    const found = read(fd, from, to - from).lastIndexOf(NEWLINE);
    if (found >= 0) return from + found + 1;
    to = from;
  }
  return 0;
}

function withFile<T>(path: string, use: (fd: number, size: number) => T): T | undefined {
  let fd: number;
  try {
    fd = openSync(path, "r");
  } catch {
    return undefined;
  }
  try {
    return use(fd, fstatSync(fd).size);
  } finally {
    closeSync(fd);
  }
}

/** The position after the complete lines in the first `size` bytes; undefined when there is no such file. */
export function streamAfter(path: string, size: number): Stream | undefined {
  return withFile(path, (fd, now) => streamAt(fd, completeUntil(fd, Math.min(size, now))));
}

/** When a transcript record was written: Claude Code, Codex and Copilot all give it a `timestamp`. */
function writtenAt(line: string): number | undefined {
  try {
    const value = (JSON.parse(line) as { timestamp?: unknown } | null)?.timestamp;
    const at = typeof value === "number" ? value : typeof value === "string" ? Date.parse(value) : NaN;
    return Number.isNaN(at) ? undefined : at;
  } catch {
    return undefined;
  }
}

/** The position of the first record written at or after `since`; after every complete line when there is none. */
export function streamSince(path: string, since: number): Stream | undefined {
  return withFile(path, (fd, size) => {
    const end = completeUntil(fd, size);
    let at = 0;
    while (at < end) {
      const stop = lineEnd(fd, at, end);
      if (stop < 0) break;
      const written =
        stop - at <= PART_BYTES ? writtenAt(read(fd, at, stop - at).toString("utf8")) : undefined;
      if (written !== undefined && written >= since) return streamAt(fd, at);
      at = stop + 1;
    }
    return streamAt(fd, end);
  });
}

/** Whether the file is no longer the one the stream was read from: cut off, or another one in its place. */
export function replaced(path: string, stream: Stream): boolean {
  return withFile(path, (fd, size) => !same(fd, size, stream)) ?? false;
}

/** Whether there is a file under the path that can be read. */
export const readable = (path: string): boolean => withFile(path, () => true) ?? false;

/** How much of the file, up to `limit`, was not read yet, complete lines or not. */
export function unread(path: string, stream: Stream, limit = Infinity): number {
  return withFile(path, (_, size) => Math.max(0, Math.min(size, limit) - stream.offset)) ?? 0;
}

/**
 * The next piece of the transcript, up to byte `limit`; undefined when there is no complete line. With `last` (the
 * session ended) a last line without a newline counts when it is a whole JSON record, so a line that was cut off
 * never does.
 */
export function nextPiece(path: string, stream: Stream, limit = Infinity, last = false): Piece | undefined {
  return withFile(path, (fd, size) => {
    const from = stream.offset;
    const end = Math.min(size, limit);
    if (end <= from) return undefined;
    const data = read(fd, from, Math.min(PART_BYTES, end - from));
    const stop = data.lastIndexOf(NEWLINE);
    if (stop >= 0) {
      const text = data.subarray(0, stop).toString("utf8");
      return { lines: text.split("\n"), bytes: stop + 1, stream: streamAt(fd, from + stop + 1) };
    }
    if (data.length < end - from) {
      const long = lineEnd(fd, from, end);
      return long < 0 ? undefined : { tooLong: long - from, stream: streamAt(fd, long + 1) };
    }
    const line = data.toString("utf8");
    if (!last || !isRecord(line)) return undefined;
    return { lines: [line], bytes: data.length, stream: streamAt(fd, end) };
  });
}

function isRecord(line: string): boolean {
  try {
    const value = JSON.parse(line) as unknown;
    return typeof value === "object" && value !== null;
  } catch {
    return false;
  }
}
