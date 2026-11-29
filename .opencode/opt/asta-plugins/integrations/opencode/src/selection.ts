import { mkdir, readFile, rename, rm, writeFile } from "node:fs/promises"
import { randomUUID } from "node:crypto"
import { dirname, join, resolve } from "node:path"
import type { Catalog } from "./catalog.js"

export interface Selection {
  enabledBundles: string[]
  enabledSkills: string[]
  disabledSkills: string[]
}

export function selectionPath(project: string): string {
  return join(resolve(project), ".opencode", "asta-skills.json")
}

export function parseSelection(value: unknown, catalog: Catalog): Selection {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Asta skill selection must be an object")
  const object = value as Record<string, unknown>
  const fields = ["enabledBundles", "enabledSkills", "disabledSkills"] as const
  for (const key of Object.keys(object)) {
    if (!fields.includes(key as typeof fields[number])) throw new Error(`Unknown selection field: ${key}`)
  }
  const selection: Selection = { enabledBundles: [], enabledSkills: [], disabledSkills: [] }
  for (const field of fields) {
    const items = object[field] === undefined ? [] : object[field]
    if (!Array.isArray(items) || items.some((item) => typeof item !== "string")) {
      throw new Error(`${field} must be an array of strings`)
    }
    const known = field === "enabledBundles" ? catalog.bundles : catalog.skills.map((skill) => skill.id)
    for (const item of items) {
      if (!known.includes(item)) throw new Error(`Unknown ${field === "enabledBundles" ? "bundle" : "skill"}: ${item}`)
    }
    selection[field] = [...new Set(items)].sort()
  }
  return selection
}

export async function readSelection(path: string, catalog: Catalog): Promise<Selection> {
  try {
    return parseSelection(JSON.parse(await readFile(path, "utf8")), catalog)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") return parseSelection({}, catalog)
    throw new Error(`Cannot read ${path}: ${(error as Error).message}`, { cause: error })
  }
}

export async function writeSelection(path: string, selection: Selection): Promise<void> {
  await mkdir(dirname(path), { recursive: true })
  const temporary = `${path}.${randomUUID()}.tmp`
  try {
    await writeFile(temporary, `${JSON.stringify(selection, null, 2)}\n`, { flag: "wx", mode: 0o600 })
    await rename(temporary, path)
  } finally {
    await rm(temporary, { force: true })
  }
}

export function advertisedIDs(selection: Selection, catalog: Catalog): Set<string> {
  const enabled = new Set(selection.enabledSkills)
  for (const skill of catalog.skills) {
    if (selection.enabledBundles.includes(skill.bundle)) enabled.add(skill.id)
  }
  for (const id of selection.disabledSkills) enabled.delete(id)
  return enabled
}

export function changeSelection(selection: Selection, catalog: Catalog, action: string, target?: string): Selection {
  const next = structuredClone(selection)
  if (action === "reset") {
    if (target) throw new Error("reset takes no arguments")
    return parseSelection({}, catalog)
  }
  if (action === "enable" || action === "disable") {
    if (!catalog.skills.some((skill) => skill.id === target)) throw new Error(`Unknown skill: ${target ?? "(missing ID)"}`)
    next.enabledSkills = next.enabledSkills.filter((id) => id !== target)
    next.disabledSkills = next.disabledSkills.filter((id) => id !== target)
    next[action === "enable" ? "enabledSkills" : "disabledSkills"].push(target!)
  } else if (action === "enable-bundle" || action === "disable-bundle") {
    if (!catalog.bundles.includes(target!)) throw new Error(`Unknown bundle: ${target ?? "(missing name)"}`)
    const members = new Set(catalog.skills.filter((skill) => skill.bundle === target).map((skill) => skill.id))
    next.enabledBundles = next.enabledBundles.filter((bundle) => bundle !== target)
    next.enabledSkills = next.enabledSkills.filter((id) => !members.has(id))
    next.disabledSkills = next.disabledSkills.filter((id) => !members.has(id))
    if (action === "enable-bundle") next.enabledBundles.push(target!)
  } else {
    throw new Error(`Unknown action: ${action}`)
  }
  return parseSelection(next, catalog)
}

export function describeSelection(selection: Selection, catalog: Catalog, path: string, list = false): string {
  const enabled = advertisedIDs(selection, catalog)
  const lines = [`Asta skills: ${enabled.size}/${catalog.skills.length} advertised; all remain explicitly callable.`, `Selection: ${path}`]
  if (list) {
    lines.push("", ...catalog.skills.map((skill) => `${enabled.has(skill.id) ? "enabled" : "manual-only"}\t${skill.id}`))
  }
  return lines.join("\n")
}
