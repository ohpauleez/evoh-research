import { cp, mkdir, readFile, readdir, rm, writeFile } from "node:fs/promises"
import { dirname, join, resolve } from "node:path"
import { fileURLToPath } from "node:url"
import { stringify } from "yaml"
import { normalizeInstructions, runtimeInstructions, splitSkill } from "../dist/catalog.js"

const packageRoot = resolve(dirname(fileURLToPath(import.meta.url)), "..")
const repoRoot = resolve(packageRoot, "../..")
const dist = join(packageRoot, "dist")
const marketplace = JSON.parse(await readFile(join(repoRoot, ".claude-plugin/marketplace.json"), "utf8"))
const packageInfo = JSON.parse(await readFile(join(packageRoot, "package.json"), "utf8"))
const catalog = { version: packageInfo.version, bundles: [], skills: [] }
const sources = new Map()

for (const plugin of marketplace.plugins) {
  if (plugin.version !== catalog.version) throw new Error(`Version mismatch for ${plugin.name}; run make set-version`)
  catalog.bundles.push(plugin.name)
  const source = resolve(repoRoot, plugin.source, "skills")
  for (const directory of (await readdir(source, { withFileTypes: true })).sort((a, b) => a.name.localeCompare(b.name))) {
    if (!directory.isDirectory()) continue
    const path = join(source, directory.name, "SKILL.md")
    const skill = splitSkill(await readFile(path, "utf8"))
    if (skill.frontmatter.name !== directory.name || typeof skill.frontmatter.description !== "string") {
      throw new Error(`Invalid skill name or description: ${path}`)
    }
    const entry = {
      id: `${plugin.name}-${directory.name}`,
      name: directory.name,
      bundle: plugin.name,
      description: skill.frontmatter.description,
      dependencies: [],
    }
    catalog.skills.push(entry)
    sources.set(entry.id, { path, ...skill })
  }
}

for (const entry of catalog.skills) {
  const source = sources.get(entry.id)
  const references = `${source.frontmatter["allowed-tools"] ?? ""}\n${source.content}`
  entry.dependencies = catalog.skills.filter((candidate) => {
    if (candidate.id === entry.id) return false
    // Include same-bundle handoffs and explicit cross-bundle references. Tool
    // permissions with a bundle wildcard do not advertise or preload that bundle.
    return references.includes(`${candidate.bundle}:${candidate.name}`)
      || references.includes(`**${candidate.name}**`)
      || references.includes(`\`${candidate.name}\``)
      || references.includes(`**${/^# (.+)$/m.exec(sources.get(candidate.id).content)?.[1]}**`)
  }).map((candidate) => candidate.id)
  normalizeInstructions(source.content, catalog)
}

await rm(join(dist, "skills"), { recursive: true, force: true })
await mkdir(join(dist, "skills"), { recursive: true })

async function normalizeMarkdown(directory) {
  for (const file of await readdir(directory, { withFileTypes: true })) {
    const path = join(directory, file.name)
    if (file.isDirectory()) await normalizeMarkdown(path)
    else if (file.name.endsWith(".md")) {
      await writeFile(path, normalizeInstructions(await readFile(path, "utf8"), catalog))
    }
  }
}

for (const entry of catalog.skills) {
  const source = sources.get(entry.id)
  const target = join(dist, "skills", entry.id)
  await cp(dirname(source.path), target, { recursive: true })
  await normalizeMarkdown(target)
  // Only the OpenCode distribution gets native metadata; the shared Claude
  // definitions retain their original frontmatter and names.
  const frontmatter = {
    ...Object.fromEntries(Object.entries(source.frontmatter).filter(([key]) => ["license", "compatibility"].includes(key))),
    name: entry.id,
    description: entry.description,
    metadata: { "opencode/autoinvoke": false },
  }
  const content = `${normalizeInstructions(source.content, catalog)}\n\n${runtimeInstructions(entry, catalog)}`
  await writeFile(join(target, "SKILL.md"), `---\n${stringify(frontmatter)}---\n\n${content}\n`)
}

await writeFile(join(dist, "catalog.json"), `${JSON.stringify(catalog, null, 2)}\n`)
await cp(join(repoRoot, "LICENSE"), join(dist, "LICENSE"))
console.log(`Built ${catalog.skills.length} hidden-by-default Asta skills (${catalog.version})`)
