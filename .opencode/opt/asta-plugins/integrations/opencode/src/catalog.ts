import { readFile } from "node:fs/promises"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"
import { parse } from "yaml"

export interface CatalogEntry {
  id: string
  name: string
  bundle: string
  description: string
  dependencies: string[]
}

export interface Catalog {
  version: string
  bundles: string[]
  skills: CatalogEntry[]
}

export const distributionDirectory = dirname(fileURLToPath(import.meta.url))

export async function loadCatalog(directory = distributionDirectory): Promise<Catalog> {
  return JSON.parse(await readFile(join(directory, "catalog.json"), "utf8"))
}

export function splitSkill(markdown: string): { frontmatter: Record<string, unknown>; content: string } {
  const match = /^---\r?\n([\s\S]*?)\r?\n---(?:\r?\n|$)/.exec(markdown)
  if (!match) throw new Error("Skill is missing YAML frontmatter")
  const frontmatter: unknown = parse(match[1])
  if (!frontmatter || typeof frontmatter !== "object" || Array.isArray(frontmatter)) {
    throw new Error("Skill frontmatter must be an object")
  }
  return { frontmatter: frontmatter as Record<string, unknown>, content: markdown.slice(match[0].length).trim() }
}

// Transform instruction Markdown only. Scripts, templates and binary assets are
// copied unchanged. Fail at build time rather than ship a broken skill handoff.
export function normalizeInstructions(markdown: string, catalog: Catalog): string {
  const ids = new Set(catalog.skills.map((skill) => skill.id))
  return markdown
    .replace(/\/?(asta-(?:tools|flows|assistant|dev)):([a-z0-9-]+)/g, (_match, bundle, name) => {
      const id = `${bundle}-${name}`
      if (!ids.has(id)) throw new Error(`Unknown skill reference: ${bundle}:${name}`)
      return id
    })
    .replace(/Bash\(command="([^"\n]*)"(?:,\s*run_in_background=true)?\)/g, "$1")
    .replace(/`Bash\(\.\.\.,\s*run_in_background=true\)`/g, "the `shell` tool with `background: true`")
    .replace(/`run_in_background:\s*true`/g, "the `shell` tool's `background: true` option")
    .replace(/Run with the `shell` tool's/g, "Run using the `shell` tool's")
}

export function runtimeInstructions(entry: CatalogEntry, catalog: Catalog): string {
  const dependencies = entry.dependencies.map((id) => {
    const skill = catalog.skills.find((item) => item.id === id)!
    return `- **${skill.name}**: load the \`skill\` tool with \`{"id":"${id}"}\`.`
  }).join("\n")
  return [
    "## OpenCode execution",
    "",
    "Use OpenCode's actual tools: `shell` for commands, `read` for files, and `skill` with an exact ID for handoffs. Run long commands with `shell`'s `background: true` option and wait for its completion notification before reading results. If a tool is available through Code Mode, discover and call it through the tool catalog.",
    "",
    "Resolve supporting paths such as `assets/`, `scripts/`, and `workflows/` relative to this skill's base directory. Resolve research inputs and outputs relative to the project, unless an absolute path is specified.",
    "",
    ...(entry.id === "asta-tools-asta-cli" ? [] : [
      "If `asta` is missing or stale, explicitly load `asta-tools-asta-cli` before retrying. Hidden skills remain registered and can be loaded by exact ID; they need not be advertised first.",
      "",
    ]),
    ...(dependencies ? ["When this procedure hands off to a related skill, load its instructions explicitly (a skill handoff is not a subagent):", "", dependencies, ""] : []),
    ...(entry.id === "asta-tools-asta-cli" ? [
      "For an unreleased version whose tag is absent, check `git ls-remote --exit-code --tags https://github.com/allenai/asta-plugins.git refs/tags/v" + catalog.version + "`: only exit code 2 means the tag is absent. In that case install `git+https://github.com/allenai/asta-plugins.git@latest`, or the local checkout path for this fork. Other failures are errors to report. Do not repeatedly attempt an unavailable tag.",
      "",
    ] : []),
    ...(entry.id === "asta-dev-improve-skills" ? [
      "The private benchmark commands above explicitly run Claude Code baselines. They do not verify this OpenCode adapter. For OpenCode behavior, run `make test-opencode` in the asta-plugins checkout; consult the private benchmark's supported agent adapters before changing its `-S agent` setting.",
      "",
    ] : []),
  ].join("\n")
}
