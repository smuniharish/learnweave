import { createHash } from "node:crypto";
import { existsSync, promises as fs } from "node:fs";
import { basename, dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { execSync, spawn } from "node:child_process";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const sourceDirectory = join(root, "diagrams");
const outputDirectory = join(root, "docs", "assets", "diagrams");
const configPath = join(sourceDirectory, "mermaid-config.json");
const manifestPath = join(outputDirectory, "manifest.json");
const checkOnly = process.argv.includes("--check");
// Diagrams are rendered with exactly this Mermaid CLI version, installed globally;
// the manifest records it.
const requiredMermaidVersion = "12.2.0";
// Puppeteer's install script downloads the headless browser the CLI renders with.
const installCommand = `npm install --global --allow-scripts=puppeteer @mermaid-js/mermaid-cli@${requiredMermaidVersion}`;
const renderOptions = { scale: 2, background: "white" };

async function listMermaidFiles(directory) {
  const entries = await fs.readdir(directory, { withFileTypes: true });
  const files = await Promise.all(
    entries.map(async (entry) => {
      const entryPath = join(directory, entry.name);
      if (entry.isDirectory()) return listMermaidFiles(entryPath);
      return entry.isFile() && entry.name.endsWith(".mmd") ? [entryPath] : [];
    }),
  );
  return files.flat().sort((left, right) => left.localeCompare(right, "en"));
}

async function installedCli() {
  let globalModules;
  try {
    globalModules = execSync("npm root --global", { encoding: "utf8" }).trim();
  } catch {
    throw new Error(`npm was not found. Install Node.js, then run \`${installCommand}\`.`);
  }
  const cliPackage = join(globalModules, "@mermaid-js", "mermaid-cli");
  const cli = join(cliPackage, "src", "cli.js");
  if (!existsSync(cli)) {
    throw new Error(`Mermaid CLI is not installed. Run \`${installCommand}\`.`);
  }
  const installed = JSON.parse(await fs.readFile(join(cliPackage, "package.json"), "utf8")).version;
  if (installed !== requiredMermaidVersion) {
    throw new Error(
      `Mermaid CLI ${requiredMermaidVersion} is required; found ${installed}. Run \`${installCommand}\`.`,
    );
  }
  return cli;
}

function render(cli, source, output) {
  return new Promise((resolveRender, reject) => {
    const child = spawn(
      process.execPath,
      [
        cli,
        "-i",
        source,
        "-o",
        output,
        "-c",
        configPath,
        "-b",
        renderOptions.background,
        "-s",
        String(renderOptions.scale),
      ],
      { cwd: root, shell: false, stdio: "inherit" },
    );
    child.on("error", reject);
    child.on("close", (code) => {
      if (code === 0) resolveRender();
      else reject(new Error(`Mermaid rendering failed for ${relative(root, source)} (exit ${code}).`));
    });
  });
}

async function checksum(path) {
  // Hash with LF line endings so CRLF and LF checkouts of the same sources agree.
  const text = (await fs.readFile(path, "utf8")).replace(/\r\n/g, "\n");
  return createHash("sha256").update(text).digest("hex");
}

const pngSignature = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);

async function imageChecksum(path) {
  const bytes = await fs.readFile(path);
  if (!bytes.subarray(0, pngSignature.length).equals(pngSignature)) {
    throw new Error(`Not a PNG image: ${relative(root, path)}`);
  }
  return createHash("sha256").update(bytes).digest("hex");
}

async function listMarkdownFiles(directory) {
  const entries = await fs.readdir(directory, { withFileTypes: true });
  const files = await Promise.all(
    entries.map(async (entry) => {
      const entryPath = join(directory, entry.name);
      if (entry.isDirectory()) return listMarkdownFiles(entryPath);
      return entry.isFile() && entry.name.endsWith(".md") ? [entryPath] : [];
    }),
  );
  return files.flat();
}

// Every diagram the documentation shows must exist, and every diagram must be shown.
async function checkReferences(images) {
  const referenced = new Set();
  const missing = [];
  const pattern = /assets\/diagrams\/([\w.-]+\.png)/g;
  for (const page of await listMarkdownFiles(join(root, "docs"))) {
    for (const match of (await fs.readFile(page, "utf8")).matchAll(pattern)) {
      referenced.add(match[1]);
      if (!images.has(match[1])) missing.push(`${relative(root, page)} -> ${match[1]}`);
    }
  }
  if (missing.length > 0) throw new Error(`Documentation references missing diagrams: ${missing.join(", ")}`);
  const unused = [...images].filter((name) => !referenced.has(name));
  if (unused.length > 0) throw new Error(`Diagrams not referenced by the documentation: ${unused.join(", ")}`);
}

const files = await listMermaidFiles(sourceDirectory);
if (files.length === 0) throw new Error("No Mermaid sources found in diagrams.");
await fs.mkdir(outputDirectory, { recursive: true });
const imageName = (source) => `${basename(source, ".mmd")}.png`;
const expectedImages = new Set(files.map(imageName));
const orphanImages = (await fs.readdir(outputDirectory)).filter(
  (name) => name.endsWith(".png") && !expectedImages.has(name),
);
await checkReferences(expectedImages);

async function manifestFor(outputs) {
  return {
    mermaidVersion: requiredMermaidVersion,
    renderOptions,
    configChecksum: await checksum(configPath),
    diagrams: Object.fromEntries(
      await Promise.all(
        files.map(async (source) => {
          const name = relative(sourceDirectory, source).replace(/\\/g, "/");
          return [name, { source: await checksum(source), output: outputs[imageName(source)] }];
        }),
      ),
    ),
  };
}

async function renderedChecksums() {
  const outputs = {};
  for (const name of expectedImages) {
    const output = join(outputDirectory, name);
    if (!existsSync(output)) throw new Error(`Missing rendered diagram: ${relative(root, output)}`);
    outputs[name] = await imageChecksum(output);
  }
  return outputs;
}

if (checkOnly) {
  if (!existsSync(manifestPath)) {
    throw new Error("Missing diagram manifest. Render diagrams first.");
  }
  if (orphanImages.length > 0) {
    throw new Error(`Rendered diagrams without a source: ${orphanImages.join(", ")}`);
  }
  const actual = JSON.parse(await fs.readFile(manifestPath, "utf8"));
  const expected = await manifestFor(await renderedChecksums());
  const stale = [];
  for (const key of ["mermaidVersion", "renderOptions", "configChecksum"]) {
    if (JSON.stringify(actual[key]) !== JSON.stringify(expected[key])) stale.push(key);
  }
  const names = new Set([...Object.keys(actual.diagrams ?? {}), ...Object.keys(expected.diagrams)]);
  for (const name of [...names].sort()) {
    const recorded = actual.diagrams?.[name];
    const current = expected.diagrams[name];
    if (!recorded || !current) stale.push(`${name} (added or removed)`);
    else if (recorded.source !== current.source) stale.push(`${name} (source changed)`);
    else if (recorded.output !== current.output) stale.push(`${name} (image changed)`);
  }
  if (stale.length > 0) {
    throw new Error(`Diagrams are stale; run \`node scripts/render-diagrams.mjs\`: ${stale.join(", ")}`);
  }
  console.log(`${files.length} diagrams are current.`);
} else {
  await Promise.all(orphanImages.map((name) => fs.rm(join(outputDirectory, name))));
  // Re-render only what changed: Chrome builds differ in PNG bytes, so re-rendering
  // unchanged diagrams would churn images that are already correct.
  const force = process.argv.includes("--force");
  const previous = existsSync(manifestPath) ? JSON.parse(await fs.readFile(manifestPath, "utf8")) : {};
  const settingsChanged =
    previous.mermaidVersion !== requiredMermaidVersion ||
    JSON.stringify(previous.renderOptions) !== JSON.stringify(renderOptions) ||
    previous.configChecksum !== (await checksum(configPath));
  const stale = [];
  for (const source of files) {
    const output = join(outputDirectory, imageName(source));
    const recorded = previous.diagrams?.[relative(sourceDirectory, source).replace(/\\/g, "/")];
    const current =
      !force &&
      !settingsChanged &&
      recorded &&
      existsSync(output) &&
      recorded.source === (await checksum(source)) &&
      recorded.output === (await imageChecksum(output));
    if (!current) stale.push(source);
  }
  if (stale.length > 0) {
    const cli = await installedCli();
    for (const source of stale) {
      await render(cli, source, join(outputDirectory, imageName(source)));
    }
  }
  const manifest = await manifestFor(await renderedChecksums());
  await fs.writeFile(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`);
  console.log(`Rendered ${stale.length} of ${files.length} diagrams.`);
}
