// The S3 mailbox shared by GenieGuard and Genie Pulse. Two backends with the same three calls:
//   local – a folder (Genie Pulse's local storage: <GENIE_DATA_DIR>/objectstore), for a laptop demo
//   s3    – the real bucket, with the AWS SDK's usual credentials (profile, SSO or env on the PC; never in a file here)
import { promises as fs } from "node:fs";
import path from "node:path";

const KEY_RE = /^[A-Za-z0-9._\-/ ]{1,512}$/;
function checkKey(key) {
  if (!KEY_RE.test(key) || key.split("/").includes("..")) throw new Error(`bad key: ${key}`);
  return key;
}

export class LocalStore {
  constructor(root) { this.root = path.resolve(root); this.kind = "local"; this.where = this.root; }
  async put(key, body) {
    const p = path.join(this.root, checkKey(key));
    await fs.mkdir(path.dirname(p), { recursive: true });
    await fs.writeFile(p + ".part", body);
    await fs.rename(p + ".part", p); // never half a file: Genie Pulse reads only complete objects
  }
  async get(key) {
    try { return await fs.readFile(path.join(this.root, checkKey(key))); } catch (e) { if (e.code === "ENOENT") return null; throw e; }
  }
  async list(prefix) {
    const out = [];
    const walk = async (d) => {
      let items = [];
      try { items = await fs.readdir(d, { withFileTypes: true }); } catch { return; }
      for (const it of items) {
        const p = path.join(d, it.name);
        if (it.isDirectory()) await walk(p);
        else if (!it.name.endsWith(".part")) out.push(path.relative(this.root, p).split(path.sep).join("/"));
      }
    };
    await walk(path.join(this.root, prefix));
    return out;
  }
  async del(key) { await fs.rm(path.join(this.root, checkKey(key)), { force: true }); }
}

export class S3Store {
  constructor({ bucket, prefix = "", endpoint, region }) {
    if (!bucket) throw new Error("--bucket is needed for --store s3");
    this.bucket = bucket; this.prefix = prefix; this.endpoint = endpoint; this.region = region || "us-east-1";
    this.kind = "s3"; this.where = `s3://${bucket}/${prefix}`;
  }
  async client() {
    if (!this._c) {
      let sdk;
      try { sdk = await import("@aws-sdk/client-s3"); } catch { throw new Error("Run `npm install` first – the S3 mode needs @aws-sdk/client-s3"); }
      this.sdk = sdk;
      this._c = new sdk.S3Client({ region: this.region, ...(this.endpoint ? { endpoint: this.endpoint, forcePathStyle: true } : {}) });
    }
    return this._c;
  }
  async put(key, body) {
    const c = await this.client();
    await c.send(new this.sdk.PutObjectCommand({ Bucket: this.bucket, Key: this.prefix + checkKey(key), Body: body }));
  }
  async get(key) {
    const c = await this.client();
    try {
      const r = await c.send(new this.sdk.GetObjectCommand({ Bucket: this.bucket, Key: this.prefix + checkKey(key) }));
      return Buffer.from(await r.Body.transformToByteArray());
    } catch (e) { if (e.name === "NoSuchKey" || e.$metadata?.httpStatusCode === 404) return null; throw e; }
  }
  async list(prefix) {
    const c = await this.client();
    const out = []; let token;
    do {
      const r = await c.send(new this.sdk.ListObjectsV2Command({ Bucket: this.bucket, Prefix: this.prefix + prefix, ContinuationToken: token }));
      for (const o of r.Contents ?? []) out.push(o.Key.slice(this.prefix.length));
      token = r.IsTruncated ? r.NextContinuationToken : undefined;
    } while (token);
    return out;
  }
  async del(key) {
    const c = await this.client();
    await c.send(new this.sdk.DeleteObjectCommand({ Bucket: this.bucket, Key: this.prefix + checkKey(key) }));
  }
}

export function makeStore(opts) {
  return opts.store === "s3" ? new S3Store(opts) : new LocalStore(opts.root);
}
