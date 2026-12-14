// The files inside a .zip, read by the page itself, so opening zipped replays needs no download from another
// site. Only what replays come in is read: files stored as they are or deflated (what Windows, 7-Zip and macOS
// make), up to 4 GB. A zip comes from whoever sent it, so every size is checked: a file can't unpack to more
// than its zip says, and nothing is read past the end of the zip.
"use strict";
(function () {
  const END = 0x06054b50, CENTRAL = 0x02014b50, LOCAL = 0x04034b50;
  const LONGEST_COMMENT = 0xffff, END_SIZE = 22;

  function fail(message) {
    throw new Error(message || "That .zip file couldn't be read. Unzip it and choose the .rec files instead.");
  }

  async function view(blob, start, end) {
    if (start < 0 || end > blob.size || start > end) fail();
    return new DataView(await blob.slice(start, end).arrayBuffer());
  }

  // a stream that errors once more than `limit` bytes have come through it
  function capped(limit, name) {
    let seen = 0;
    return new TransformStream({
      transform(chunk, out) {
        seen += chunk.byteLength;
        if (seen > limit) out.error(new Error(`${name} in that .zip unpacks to more than the zip says.`));
        else out.enqueue(chunk);
      },
    });
  }

  async function read(blob, entry) {
    if (entry.encrypted) fail(`${entry.name} is password-protected. Unzip it and choose the .rec files instead.`);
    const head = await view(blob, entry.at, entry.at + 30);
    if (head.getUint32(0, true) !== LOCAL) fail();
    const start = entry.at + 30 + head.getUint16(26, true) + head.getUint16(28, true);
    if (start + entry.packed > blob.size) fail();
    const data = blob.slice(start, start + entry.packed);
    if (entry.method === 0) {
      if (entry.packed !== entry.size) fail();
      return data;
    }
    if (entry.method !== 8) fail(`${entry.name} is packed in a way this page can't read. Unzip it and choose the .rec files instead.`);
    if (typeof DecompressionStream === "undefined") fail("This browser can't open .zip files. Update it, or unzip the file and choose the .rec files.");
    const out = await new Response(data.stream().pipeThrough(new DecompressionStream("deflate-raw"))
      .pipeThrough(capped(entry.size, entry.name))).blob();
    if (out.size !== entry.size) fail();
    return out;
  }

  // Every entry of the zip `blob`: { name, dir, size (unpacked, in bytes), blob() (its contents, read when asked) }.
  async function entries(blob) {
    const from = Math.max(0, blob.size - END_SIZE - LONGEST_COMMENT);
    const tail = await view(blob, from, blob.size);
    let end = -1;
    for (let i = tail.byteLength - END_SIZE; i >= 0; i--) {
      if (tail.getUint32(i, true) === END) { end = i; break; }
    }
    if (end < 0) fail();
    const count = tail.getUint16(end + 10, true), size = tail.getUint32(end + 12, true);
    const offset = tail.getUint32(end + 16, true);
    if (count === 0xffff || offset === 0xffffffff) fail("That .zip file is too big to read here. Unzip it and choose the .rec files instead.");
    const dir = await view(blob, offset, offset + size);
    const names = new TextDecoder();
    const found = [];
    for (let p = 0, i = 0; i < count; i++) {
      if (p + 46 > dir.byteLength || dir.getUint32(p, true) !== CENTRAL) fail();
      const nameLength = dir.getUint16(p + 28, true);
      const next = p + 46 + nameLength + dir.getUint16(p + 30, true) + dir.getUint16(p + 32, true);
      if (next > dir.byteLength) fail();
      const name = names.decode(new Uint8Array(dir.buffer, dir.byteOffset + p + 46, nameLength));
      const entry = { name, encrypted: (dir.getUint16(p + 8, true) & 1) === 1, method: dir.getUint16(p + 10, true),
                      packed: dir.getUint32(p + 20, true), size: dir.getUint32(p + 24, true), at: dir.getUint32(p + 42, true) };
      found.push({ name, dir: name.endsWith("/"), size: entry.size, blob: () => read(blob, entry) });
      p = next;
    }
    return found;
  }

  (typeof window !== "undefined" ? window : globalThis).R6Unzip = { entries };
})();
