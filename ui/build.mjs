// Builds the panel into a single file: the chat's sandbox loads nothing from outside.
import { build } from "esbuild";
import { readFile, writeFile } from "node:fs/promises";

const bundle = async (code) => (await build({
  stdin: { contents: code, resolveDir: import.meta.dirname }, bundle: true, minify: true, write: false, format: "iife", target: "es2022",
})).outputFiles[0].text.replaceAll("</script", "<\\/script");

const sdk = await bundle(`import {App, applyDocumentTheme} from "@modelcontextprotocol/ext-apps"; globalThis.ExtApps = {App, applyDocumentTheme};`);
const source = await readFile(new URL("panel.src.html", import.meta.url), "utf8");
const panel = source.replace("/*SDK*/", () => sdk);
await writeFile(new URL("../bot_control/panel.html", import.meta.url), panel);
console.log("panel", Math.round(panel.length / 1024), "KB");
