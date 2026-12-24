// PUS-T5.2 (session 142 lane E-UI): picking files and folders, and the upload-session flow of CONTRACTS C-C 3.3.
//
// Picking (DESIGN 4.2): a folder picked with `webkitdirectory`, or dragged in (walked through `webkitGetAsEntry`),
// is ONE folder: its name is the folder record's name and every file's relpath is relative to it. Loose files
// carry their own name as relpath and no folder. Browsers expose no OS path.
//
// Uploading: open a session (the server reserves the bytes or refuses with over_quota / file_too_large and nothing
// is reserved), send the declared parts (each part's field name is its file_seq), commit. Any failure after the
// session opened discards it, so a cancelled or failed selection releases its reservation at once.
import {
  type CommitResult,
  type FolderChoice,
  type UploadSession,
  commitUploadSession,
  discardUploadSession,
  openUploadSession,
  uploadSessionFiles,
} from "../../api/store";

export interface PickedFile {
  relpath: string;
  file: File;
}

export interface Picked {
  /** The picked folder's name (a folder pick or one dragged folder); null for loose files. */
  folderName: string | null;
  files: PickedFile[];
}

function splitTop(path: string): [string, string] {
  const i = path.indexOf("/");
  return i < 0 ? ["", path] : [path.slice(0, i), path.slice(i + 1)];
}

/** Files from an <input type=file>: with `webkitdirectory` each carries `webkitRelativePath` ("Top/sub/a.pdf"). */
export function fromInputFiles(list: ArrayLike<File>, folderPick: boolean): Picked {
  const files = Array.from(list);
  if (!folderPick)
    return { folderName: null, files: files.map((f) => ({ relpath: f.name, file: f })) };
  let folderName: string | null = null;
  const out: PickedFile[] = [];
  for (const f of files) {
    const rel = f.webkitRelativePath || f.name;
    const [top, rest] = splitTop(rel);
    if (top && folderName === null) folderName = top;
    out.push({ relpath: rest || f.name, file: f });
  }
  return { folderName, files: out };
}

// The File and Directory Entries API, typed as far as this module reads it.
interface FsEntry {
  isFile: boolean;
  isDirectory: boolean;
  name: string;
}
interface FsFileEntry extends FsEntry {
  file(ok: (f: File) => void, err?: (e: unknown) => void): void;
}
interface FsDirEntry extends FsEntry {
  createReader(): { readEntries(ok: (es: FsEntry[]) => void, err?: (e: unknown) => void): void };
}

function fileOf(e: FsFileEntry): Promise<File> {
  return new Promise((ok, err) => e.file(ok, err));
}

async function childrenOf(d: FsDirEntry): Promise<FsEntry[]> {
  const reader = d.createReader();
  const all: FsEntry[] = [];
  // readEntries returns the entries in batches; an empty batch ends the directory.
  for (;;) {
    const batch = await new Promise<FsEntry[]>((ok, err) => reader.readEntries(ok, err));
    if (batch.length === 0) return all;
    all.push(...batch);
  }
}

async function walk(e: FsEntry, prefix: string, out: PickedFile[]): Promise<void> {
  if (e.isFile) {
    out.push({ relpath: prefix + e.name, file: await fileOf(e as FsFileEntry) });
  } else if (e.isDirectory) {
    for (const c of await childrenOf(e as FsDirEntry)) await walk(c, `${prefix}${e.name}/`, out);
  }
}

/** A drop: one folder alone is a folder upload (relpaths relative to it); anything else is loose files. */
export async function fromDropEntries(entries: FsEntry[]): Promise<Picked> {
  if (entries.length === 1 && entries[0].isDirectory) {
    const out: PickedFile[] = [];
    for (const c of await childrenOf(entries[0] as FsDirEntry)) await walk(c, "", out);
    return { folderName: entries[0].name, files: out };
  }
  const out: PickedFile[] = [];
  for (const e of entries) await walk(e, "", out);
  return { folderName: null, files: out };
}

/** The entries of a DataTransfer (null when the browser does not offer `webkitGetAsEntry`: use its files). */
export function dropEntries(dt: DataTransfer): FsEntry[] | null {
  const items = Array.from(dt.items ?? []);
  if (items.length === 0 || typeof items[0].webkitGetAsEntry !== "function") return null;
  return items
    .map((it) => it.webkitGetAsEntry() as unknown as FsEntry | null)
    .filter((e): e is FsEntry => e !== null);
}

/** Parts per request: at most this many files and this many bytes (one part always goes, whatever its size). */
export const BATCH_FILES = 8;
export const BATCH_BYTES = 64 * 1024 * 1024;

export function batches<T extends { file: Blob }>(parts: T[]): T[][] {
  const out: T[][] = [];
  let cur: T[] = [];
  let bytes = 0;
  for (const p of parts) {
    if (cur.length > 0 && (cur.length >= BATCH_FILES || bytes + p.file.size > BATCH_BYTES)) {
      out.push(cur);
      cur = [];
      bytes = 0;
    }
    cur.push(p);
    bytes += p.file.size;
  }
  if (cur.length > 0) out.push(cur);
  return out;
}

export interface UploadOutcome {
  session: UploadSession;
  commit: CommitResult;
}

export interface UploadDeps {
  open: typeof openUploadSession;
  send: typeof uploadSessionFiles;
  commit: typeof commitUploadSession;
  discard: typeof discardUploadSession;
}

const LIVE: UploadDeps = {
  open: openUploadSession,
  send: uploadSessionFiles,
  commit: commitUploadSession,
  discard: discardUploadSession,
};

/** Open, send, commit. `onProgress(sentFiles, totalFiles)` after each request. A failure after the open discards the
 * session (best effort) and is re-thrown; a refusal at the open (UploadRefused) reserved nothing. */
export async function uploadPicked(
  picked: Picked,
  folder: FolderChoice,
  onProgress: (sent: number, total: number) => void = () => {},
  deps: UploadDeps = LIVE,
): Promise<UploadOutcome> {
  const session = await deps.open(
    picked.files.map((f) => ({ relpath: f.relpath, size: f.file.size })),
    folder,
  );
  try {
    const byRel = new Map(picked.files.map((f) => [f.relpath, f.file]));
    const parts = session.files
      .map((d) => ({ file_seq: d.file_seq, file: byRel.get(d.relpath) }))
      .filter((p): p is { file_seq: number; file: File } => p.file !== undefined);
    let sent = 0;
    onProgress(0, parts.length);
    for (const b of batches(parts)) {
      await deps.send(session.session_id, b);
      sent += b.length;
      onProgress(sent, parts.length);
    }
    const commit = await deps.commit(session.session_id);
    return { session, commit };
  } catch (e) {
    try {
      await deps.discard(session.session_id);
    } catch {
      // The session expires on its own; the reservation goes with it.
    }
    throw e;
  }
}

/** Re-sync hashes this many files at a time: each hash holds its whole file in memory (SubtleCrypto has no
 * streaming digest), so a folder is never read in at once (review MINOR-2). */
export const HASH_CONCURRENCY = 3;

/** `fn` over `items` with at most `limit` calls in flight; results in input order; the first failure rejects. */
export async function mapLimit<T, R>(
  items: readonly T[],
  limit: number,
  fn: (item: T) => Promise<R>,
): Promise<R[]> {
  const out = new Array<R>(items.length);
  let next = 0;
  const worker = async () => {
    while (next < items.length) {
      const i = next++;
      out[i] = await fn(items[i]);
    }
  };
  await Promise.all(Array.from({ length: Math.max(1, Math.min(limit, items.length)) }, worker));
  return out;
}

/** sha256 of a file as lowercase hex (re-sync, C-C 3.3). */
export async function sha256Hex(file: Blob): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", await bytesOf(file));
  return Array.from(new Uint8Array(digest))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

function bytesOf(blob: Blob): Promise<ArrayBuffer> {
  if (typeof blob.arrayBuffer === "function") return blob.arrayBuffer();
  // Older engines (and jsdom) have no Blob.arrayBuffer: read it through a FileReader.
  return new Promise((ok, err) => {
    const r = new FileReader();
    r.onload = () => ok(r.result as ArrayBuffer);
    r.onerror = () => err(r.error);
    r.readAsArrayBuffer(blob);
  });
}
