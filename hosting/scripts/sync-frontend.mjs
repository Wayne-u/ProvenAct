import { cp, mkdir, rm } from "node:fs/promises";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const source = resolve(root, "../frontend/dist");
const target = resolve(root, "public");

await mkdir(target, { recursive: true });
await rm(resolve(target, "assets"), { recursive: true, force: true });
await cp(resolve(source, "assets"), resolve(target, "assets"), { recursive: true });
await cp(resolve(source, "index.html"), resolve(target, "index.html"));
