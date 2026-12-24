// PUS-T5.2 (session 142 lane E-UI): folder picking, the batching of parts and the open / send / commit flow, with
// the discard on failure (a failed or cancelled selection releases its reservation).
import { describe, expect, it, vi } from "vitest";

import type { CommitResult, UploadSession } from "../../api/store";
import {
  BATCH_FILES,
  batches,
  fromDropEntries,
  fromInputFiles,
  mapLimit,
  sha256Hex,
  uploadPicked,
} from "./upload";

function file(name: string, size = 3, rel = ""): File {
  const f = new File(["x".repeat(size)], name);
  if (rel) Object.defineProperty(f, "webkitRelativePath", { value: rel });
  return f;
}

describe("picking", () => {
  it("a folder pick names the folder and makes relpaths relative to it", () => {
    const p = fromInputFiles(
      [file("a.pdf", 1, "Notes/a.pdf"), file("b.md", 1, "Notes/sub/b.md")],
      true,
    );
    expect(p.folderName).toBe("Notes");
    expect(p.files.map((f) => f.relpath)).toEqual(["a.pdf", "sub/b.md"]);
  });

  it("loose files carry their own names and no folder", () => {
    const p = fromInputFiles([file("a.pdf"), file("b.md")], false);
    expect(p).toMatchObject({ folderName: null });
    expect(p.files.map((f) => f.relpath)).toEqual(["a.pdf", "b.md"]);
  });

  const fe = (name: string) => ({
    isFile: true,
    isDirectory: false,
    name,
    file: (ok: (f: File) => void) => ok(file(name)),
  });
  const de = (name: string, kids: unknown[]) => {
    return {
      isFile: false,
      isDirectory: true,
      name,
      createReader: () => {
        // two batches, then the empty one that ends the directory
        const pending = [kids.slice(0, 1), kids.slice(1), []];
        return { readEntries: (ok: (e: unknown[]) => void) => ok(pending.shift() ?? []) };
      },
    };
  };

  it("one dragged folder is a folder upload, walked recursively through every readEntries batch", async () => {
    const p = await fromDropEntries([
      de("Синтетика", [fe("a.pdf"), de("sub", [fe("b.md"), fe("c.txt")])]),
    ] as never);
    expect(p.folderName).toBe("Синтетика");
    expect(p.files.map((f) => f.relpath)).toEqual(["a.pdf", "sub/b.md", "sub/c.txt"]);
  });

  it("a mixed drop is loose files (a folder's files keep their path under it)", async () => {
    const p = await fromDropEntries([fe("x.pdf"), de("d", [fe("y.md")])] as never);
    expect(p.folderName).toBeNull();
    expect(p.files.map((f) => f.relpath)).toEqual(["x.pdf", "d/y.md"]);
  });
});

describe("batches", () => {
  it("at most BATCH_FILES parts per request", () => {
    const parts = Array.from({ length: BATCH_FILES * 2 + 1 }, (_, i) => ({
      file_seq: i,
      file: file(`${i}`),
    }));
    expect(batches(parts).map((b) => b.length)).toEqual([BATCH_FILES, BATCH_FILES, 1]);
  });

  it("one part larger than the byte budget still goes, alone", () => {
    const big = { file_seq: 0, file: { size: 200 * 1024 * 1024 } as Blob };
    const small = { file_seq: 1, file: file("s") };
    expect(batches([small, big, small]).map((b) => b.map((p) => p.file_seq))).toEqual([
      [1],
      [0],
      [1],
    ]);
  });
});

const SESSION: UploadSession = {
  session_id: "s-1",
  expires_at: "2026-11-13T10:00:00Z",
  reserved_bytes: 6,
  slack_bytes: 0,
  files: [
    { relpath: "a.pdf", file_seq: 0 },
    { relpath: "b.md", file_seq: 1 },
  ],
  skipped: [{ relpath: "c.exe", reason: "unsupported" }],
};
const COMMIT: CommitResult = {
  session_id: "s-1",
  files: [
    { file_seq: 0, relpath: "a.pdf", outcome: "accepted", doc_id: "d-0" },
    { file_seq: 1, relpath: "b.md", outcome: "duplicate", doc_id: "d-1" },
  ],
  used_bytes: 6,
  remaining_bytes: 100,
};

describe("the upload flow", () => {
  const picked = {
    folderName: "F",
    files: ["a.pdf", "b.md", "c.exe"].map((n) => ({ relpath: n, file: file(n) })),
  };

  it("declares every file, sends only the declared parts by file_seq, then commits", async () => {
    const deps = {
      open: vi.fn().mockResolvedValue(SESSION),
      send: vi.fn().mockResolvedValue({ received: [], received_bytes: 6 }),
      commit: vi.fn().mockResolvedValue(COMMIT),
      discard: vi.fn(),
    };
    const progress: string[] = [];
    const out = await uploadPicked(
      picked,
      { name: "F" },
      (s, t) => progress.push(`${s}/${t}`),
      deps,
    );
    expect(deps.open).toHaveBeenCalledWith(
      [
        { relpath: "a.pdf", size: 3 },
        { relpath: "b.md", size: 3 },
        { relpath: "c.exe", size: 3 },
      ],
      { name: "F" },
    );
    expect(deps.send.mock.calls[0][1].map((p: { file_seq: number }) => p.file_seq)).toEqual([0, 1]);
    expect(deps.commit).toHaveBeenCalledWith("s-1");
    expect(deps.discard).not.toHaveBeenCalled();
    expect(out.commit).toBe(COMMIT);
    expect(progress).toEqual(["0/2", "2/2"]);
  });

  it("a failed send discards the session and re-throws", async () => {
    const deps = {
      open: vi.fn().mockResolvedValue(SESSION),
      send: vi.fn().mockRejectedValue(new Error("over_reservation")),
      commit: vi.fn(),
      discard: vi.fn().mockResolvedValue({ discarded: true }),
    };
    await expect(uploadPicked(picked, null, undefined, deps)).rejects.toThrow("over_reservation");
    expect(deps.discard).toHaveBeenCalledWith("s-1");
    expect(deps.commit).not.toHaveBeenCalled();
  });

  it("a refusal at the open sends nothing and discards nothing (nothing was reserved)", async () => {
    const deps = {
      open: vi.fn().mockRejectedValue(new Error("over_quota")),
      send: vi.fn(),
      commit: vi.fn(),
      discard: vi.fn(),
    };
    await expect(uploadPicked(picked, null, undefined, deps)).rejects.toThrow("over_quota");
    expect(deps.send).not.toHaveBeenCalled();
    expect(deps.discard).not.toHaveBeenCalled();
  });
});

describe("sha256Hex", () => {
  it("is the lowercase hex digest", async () => {
    expect(await sha256Hex(new Blob(["abc"]))).toBe(
      "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    );
  });
});

describe("hashing a folder for re-sync (review MINOR-2)", () => {
  it("hashes with bounded concurrency, in order, so a large folder is never read into memory at once", async () => {
    let inFlight = 0;
    let peak = 0;
    const out = await mapLimit([1, 2, 3, 4, 5, 6, 7], 2, async (n) => {
      inFlight += 1;
      peak = Math.max(peak, inFlight);
      await new Promise((r) => setTimeout(r, 1));
      inFlight -= 1;
      return n * 10;
    });
    expect(out).toEqual([10, 20, 30, 40, 50, 60, 70]);
    expect(peak).toBe(2);
  });

  it("a failure rejects the whole run", async () => {
    await expect(
      mapLimit([1, 2, 3], 2, async (n) => {
        if (n === 2) throw new Error("boom");
        return n;
      }),
    ).rejects.toThrow("boom");
  });
});
