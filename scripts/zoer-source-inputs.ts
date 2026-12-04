// Prints a sha256 per source-only dependency/config input, read from <root>.
// Run inside the backend base image with Bun, once for its /app and once for the
// synced source, and compare. SDK workspace package versions and export maps are
// left out: the source-only image copies all of sdk/packages, so they change
// nothing that was installed. Any dependency change still differs.
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const [root, ...files] = process.argv.slice(2);
if (!root || files.length === 0) throw new Error("usage: zoer-source-inputs.ts <root> <file>...");
for (const file of files) {
  let text = readFileSync(join(root, file), "utf8");
  if (/^sdk\/packages\/[^/]+\/package\.json$/.test(file)) {
    const { version: _version, exports: _exports, ...rest } = JSON.parse(text);
    text = JSON.stringify(rest);
  } else if (file === "bun.lock") {
    // Workspace entries are the only six-space-indented "version" lines.
    text = text.split("\n").filter((line) => !/^ {6}"version": "[^"]+",$/.test(line)).join("\n");
  }
  console.log(`${createHash("sha256").update(text).digest("hex")}  ${file}`);
}
