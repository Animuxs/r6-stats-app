/* End-to-end encryption for the shared team workspace. All of it runs in the browser, so the team
 * server, and whoever runs it (the developers included), only ever receives:
 *   - account: a SHA-256 hash of the team email, never the address itself;
 *   - proofs: values derived from the PIN and the recovery code that the server can check, but that
 *     can't be turned back into either or used to decrypt anything;
 *   - the team key, encrypted with the PIN and again with the recovery code;
 *   - the workspace (team name, matches, players, rosters, notes), compressed then encrypted with
 *     the team key (AES-256-GCM).
 * Keys come from PBKDF2-SHA-256 then HKDF: one branch is the proof, the other the key that opens the
 * team key, so a server holding the proof still can't read a thing. The PIN (96 bits) and recovery code
 * (192 bits) are made here from crypto.getRandomValues, never by the server.
 */
(() => {
  "use strict";
  const webcrypto = globalThis.crypto, subtle = webcrypto.subtle, encoder = new TextEncoder();
  const ITERATIONS = 200000;
  const ENVELOPE = /^v2\.[A-Za-z0-9_-]{16}\.[A-Za-z0-9_-]{22,}$/;
  const EMAIL = /^[a-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})$/;
  const hex = bytes => Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, "0")).join("");
  const unhex = text => Uint8Array.from(text.match(/../g) || [], pair => parseInt(pair, 16));
  const random = size => webcrypto.getRandomValues(new Uint8Array(size));
  function b64(bytes) {
    let text = "";
    const view = new Uint8Array(bytes);
    for (let i = 0; i < view.length; i += 0x8000) text += String.fromCharCode(...view.subarray(i, i + 0x8000));
    return btoa(text).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
  }
  const unb64 = text => Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), c => c.charCodeAt(0));

  function address(value) {
    const text = String(value ?? "").trim().toLowerCase();
    if (text.length > 254 || !EMAIL.test(text)) throw Error("Enter the team email address, like captain@example.com.");
    return text;
  }
  /** The team's id on the server: a hash of its email, so the server never learns the address. */
  async function account(email) {
    return hex(await subtle.digest("SHA-256", encoder.encode("r6-team-account:v2:" + address(email))));
  }
  /** The proof the server checks, and the key that opens the team key, both from one secret. */
  async function fromSecret(team, secret) {
    if (typeof secret !== "string" || !/^[a-f0-9]{24,64}$/.test(secret.trim().toLowerCase()))
      throw Error("Enter the PIN or recovery code exactly as it was saved.");
    const base = await subtle.importKey("raw", encoder.encode(secret.trim().toLowerCase()), "PBKDF2", false, ["deriveBits"]);
    const bits = await subtle.deriveBits({name: "PBKDF2", hash: "SHA-256", salt: encoder.encode("r6-team:v2:" + team), iterations: ITERATIONS}, base, 256);
    const branch = await subtle.importKey("raw", bits, "HKDF", false, ["deriveBits", "deriveKey"]);
    const info = label => ({name: "HKDF", hash: "SHA-256", salt: new Uint8Array(32), info: encoder.encode("r6-team:v2:" + label)});
    return {
      account: team,
      proof: hex(await subtle.deriveBits(info("proof"), branch, 256)),
      opener: await subtle.deriveKey(info("key"), branch, {name: "AES-GCM", length: 256}, false, ["encrypt", "decrypt"]),
    };
  }
  async function seal(key, bytes, context) {
    const iv = random(12);
    const sealed = await subtle.encrypt({name: "AES-GCM", iv, additionalData: encoder.encode(context)}, key, bytes);
    return `v2.${b64(iv)}.${b64(sealed)}`;
  }
  async function unseal(key, text, context) {
    if (typeof text !== "string" || !ENVELOPE.test(text)) throw Error("The shared workspace isn't encrypted the way this app expects.");
    const [, iv, sealed] = text.split(".");
    try {
      return new Uint8Array(await subtle.decrypt({name: "AES-GCM", iv: unb64(iv), additionalData: encoder.encode(context)}, key, unb64(sealed)));
    } catch {
      throw Error("This PIN or recovery code doesn't open the shared workspace, or its data was changed.");
    }
  }
  const teamKey = (raw, usage) => subtle.importKey("raw", raw, "AES-GCM", false, usage);
  async function squeeze(bytes, Stream) {
    return new Uint8Array(await new Response(new Blob([bytes]).stream().pipeThrough(new Stream("gzip"))).arrayBuffer());
  }
  /** The team key and both copies of it, encrypted with a new PIN and recovery code. */
  async function lock(team, raw) {
    const pin = hex(random(12)), recovery = hex(random(24));
    const [byPin, byRecovery] = await Promise.all([fromSecret(team, pin), fromSecret(team, recovery)]);
    return {
      pin, recovery,
      request: {
        proof: byPin.proof, recovery_proof: byRecovery.proof,
        key_pin: await seal(byPin.opener, raw, team + ":pin"),
        key_recovery: await seal(byRecovery.opener, raw, team + ":recovery"),
      },
    };
  }
  /** Encrypt `value` (any JSON) with the team key `key` (hex), for the server to keep. */
  async function encrypt(team, key, value) {
    const packed = await squeeze(encoder.encode(JSON.stringify(value)), CompressionStream);
    return seal(await teamKey(unhex(key), ["encrypt"]), packed, team + ":data");
  }
  async function decrypt(team, key, data) {
    const packed = await unseal(await teamKey(unhex(key), ["decrypt"]), data, team + ":data");
    return JSON.parse(new TextDecoder().decode(await squeeze(packed, DecompressionStream)));
  }
  /** A new workspace for `email`: what to send to /vault/create, the PIN and recovery code to show the
   * captain once, and the team key to keep in memory. */
  async function create(email, value) {
    const team = await account(email), raw = random(32), key = hex(raw);
    const locked = await lock(team, raw);
    return {pin: locked.pin, recovery: locked.recovery, account: team, key,
      request: {account: team, ...locked.request, data: await encrypt(team, key, value)}};
  }
  /** What signing in sends (account and proof), plus the opener kept here for the key that comes back. */
  async function credentials(email, secret) { return fromSecret(await account(email), secret); }
  /** The team key (hex) from the encrypted copy the server returned, opened with `creds`. */
  async function open(creds, sealed, which) { return hex(await unseal(creds.opener, sealed, creds.account + ":" + which)); }
  /** A new PIN and recovery code for the same team key, after the old recovery code opened it. */
  async function rekey(team, key) { return lock(team, unhex(key)); }

  const api = {ITERATIONS, address, account, credentials, open, create, rekey, encrypt, decrypt};
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else window.R6TeamCrypto = api;
})();
