#!/usr/bin/env node
import { resolve } from "node:path"
import { loadCatalog } from "./catalog.js"
import { doctor } from "./doctor.js"
import { changeSelection, describeSelection, readSelection, selectionPath, writeSelection } from "./selection.js"

export const help = `Usage: asta-skills [--project DIRECTORY] <command> [ID or BUNDLE]

Commands:
  list                     List enabled and manual-only skills
  enable ID                Advertise one skill
  disable ID               Hide one skill, keeping it callable
  enable-bundle BUNDLE     Advertise a bundle, clearing its exceptions
  disable-bundle BUNDLE    Hide a bundle, clearing its exceptions
  reset                    Hide all Asta skills
  doctor                   Check Python, uv and CLI versions

Bundles: asta-tools, asta-flows, asta-assistant, asta-dev
Selections are stored in DIRECTORY/.opencode/asta-skills.json.
In OpenCode use /asta-skills with the same commands, plus setup.`

async function main(): Promise<void> {
  const args = process.argv.slice(2)
  let project = process.cwd()
  const index = args.indexOf("--project")
  if (index !== -1) {
    if (!args[index + 1] || args[index + 1].startsWith("--")) throw new Error("--project requires a directory")
    project = resolve(args[index + 1])
    args.splice(index, 2)
  }
  const [action, target, extra] = args
  if (!action || action === "--help" || action === "help") {
    console.log(help)
    return
  }
  if (extra || ((action === "list" || action === "doctor") && target)) throw new Error("Unexpected argument")
  const catalog = await loadCatalog()
  if (action === "doctor") {
    console.log(await doctor(catalog.version))
    return
  }
  const path = selectionPath(project)
  let selection = await readSelection(path, catalog)
  if (action !== "list") {
    selection = changeSelection(selection, catalog, action, target)
    await writeSelection(path, selection)
  }
  console.log(describeSelection(selection, catalog, path, action === "list"))
  if (action !== "list") console.log("OpenCode applies file changes on the next user prompt; in-app toggles apply immediately to future steps.")
}

main().catch((error) => {
  console.error((error as Error).message)
  process.exitCode = 1
})
