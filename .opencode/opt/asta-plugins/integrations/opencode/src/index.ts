import { readFile } from "node:fs/promises"
import { join } from "node:path"
import { Plugin, Skill } from "@opencode/plugin"
import { distributionDirectory, loadCatalog, splitSkill } from "./catalog.js"
import { doctor } from "./doctor.js"
import { Asta } from "./rpc.js"
import { advertisedIDs, changeSelection, describeSelection, readSelection, selectionPath, writeSelection } from "./selection.js"

export default Plugin.define({
  id: "asta",
  async setup(ctx) {
    const catalog = await loadCatalog()
    const feedback = await ctx.rpc.register(Asta, {})
    const path = selectionPath(ctx.location.directory)
    let selection = await readSelection(path, catalog)
    const skills = await Promise.all(catalog.skills.map(async (entry) => {
      const skillPath = join(distributionDirectory, "skills", entry.id, "SKILL.md")
      const { content } = splitSkill(await readFile(skillPath, "utf8"))
      return {
        id: Skill.ID.make(entry.id),
        name: Skill.Name.make(entry.name),
        description: entry.description,
        path: Skill.Info.fields.path.make(skillPath),
        content,
        autoinvoke: false,
      }
    }))

    await ctx.skill.transform((editor) => {
      const enabled = advertisedIDs(selection, catalog)
      for (const skill of skills) editor.add({ ...skill, autoinvoke: enabled.has(skill.id) })
    })

    // Serialize command updates with prompt refreshes so a delayed read cannot
    // replace a newer in-app selection. Each update rereads externally edited state.
    let pending: Promise<unknown> = Promise.resolve()
    function exclusive<T>(work: () => Promise<T>): Promise<T> {
      const result = pending.then(work)
      pending = result.catch(() => {})
      return result
    }

    async function refresh(): Promise<void> {
      const next = await readSelection(path, catalog)
      if (JSON.stringify(next) === JSON.stringify(selection)) return
      selection = next
      await ctx.skill.reload()
    }

    await ctx.session.hook("prompt", () => exclusive(refresh))
    await ctx.command.transform((editor) => {
      editor.add({
        name: "asta-skills",
        description: "Manage project Asta skill visibility: list, enable/disable ID, enable/disable-bundle, reset, doctor, setup",
        async execute({ sessionID, prompt, delivery }) {
          const args = prompt.text.trim().split(/\s+/).filter(Boolean)
          const [action = "list", target, extra] = args
          if (action === "setup") {
            if (target) throw new Error("setup takes no arguments")
            await ctx.session.prompt({
              sessionID,
              text: "Check and install/update the Asta CLI for this project using the attached installer skill, then report the installed version.",
              skills: [{ id: Skill.ID.make("asta-tools-asta-cli") }],
              delivery,
            })
            return
          }
          let text: string
          if (action === "doctor") {
            if (target) throw new Error("doctor takes no arguments")
            text = await doctor(catalog.version)
          } else {
            text = await exclusive(async () => {
              if (extra || (action === "list" && target)) throw new Error("Unexpected argument")
              await refresh()
              if (action !== "list") {
                const next = changeSelection(selection, catalog, action, target)
                await writeSelection(path, next)
                selection = next
                await ctx.skill.reload()
              }
              return describeSelection(selection, catalog, path, action === "list")
            })
          }
          // An idle session does not drain synthetic messages with resume:false.
          // Live UI feedback must not depend on the agent running another turn.
          await feedback.events.emit("status", { sessionID, text })
        },
      })
    })
  },
})
