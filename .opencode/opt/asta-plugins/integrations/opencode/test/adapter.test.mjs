import assert from "node:assert/strict"
import { existsSync } from "node:fs"
import { mkdir, mkdtemp, readFile, readdir, rm, writeFile } from "node:fs/promises"
import { join } from "node:path"
import { tmpdir } from "node:os"
import { fileURLToPath } from "node:url"
import { execFile } from "node:child_process"
import { promisify } from "node:util"
import test from "node:test"
import plugin from "../dist/index.js"
import { loadCatalog, normalizeInstructions, splitSkill } from "../dist/catalog.js"
import { advertisedIDs, changeSelection, parseSelection, readSelection, selectionPath, writeSelection } from "../dist/selection.js"

const catalog = await loadCatalog()
const temporaryRoot = existsSync("/tmp/opencode") ? "/tmp/opencode" : tmpdir()

async function project(t) {
  const path = await mkdtemp(join(temporaryRoot, "asta-selection-"))
  t.after(() => rm(path, { recursive: true, force: true }))
  return path
}

async function harness(directory) {
  let transform
  const registry = new Map([["workspace", { id: "workspace", content: "unrelated", autoinvoke: true }]])
  const hooks = new Map()
  const commands = new Map()
  const messages = []
  const prompts = []
  const editor = { add: (skill) => registry.set(skill.id, skill) }
  const ctx = {
    location: { directory },
    rpc: { register: async () => ({ events: { emit: async (name, data) => messages.push({ name, ...data }) } }) },
    skill: {
      transform: async (callback) => { transform = callback; callback(editor) },
      reload: async () => transform(editor),
    },
    session: {
      hook: async (name, callback) => hooks.set(name, callback),
      synthetic: async (message) => messages.push(message),
      prompt: async (prompt) => prompts.push(prompt),
    },
    command: { transform: async (callback) => callback({ add: (command) => commands.set(command.name, command) }) },
  }
  await plugin.setup(ctx)
  return {
    registry, messages, prompts,
    advertised: () => [...registry.values()].filter((skill) => skill.id.startsWith("asta-") && skill.autoinvoke).map((skill) => skill.id).sort(),
    command: (text) => commands.get("asta-skills").execute({ sessionID: "ses_test", prompt: { text }, delivery: "steer" }),
    prompt: () => hooks.get("prompt")(),
  }
}

test("catalog covers every source skill and packages all supporting files", async () => {
  const sourceIDs = []
  for (const bundle of catalog.bundles) {
    for (const dir of await readdir(new URL(`../../../plugins/${bundle}/skills/`, import.meta.url))) {
      sourceIDs.push(`${bundle}-${dir}`)
    }
  }
  assert.deepEqual(catalog.skills.map((skill) => skill.id).sort(), sourceIDs.sort())
  async function compareFiles(source, destination) {
    for (const entry of await readdir(source, { withFileTypes: true })) {
      const from = join(source, entry.name)
      const to = join(destination, entry.name)
      if (entry.isDirectory()) await compareFiles(from, to)
      else if (entry.name.endsWith(".md")) {
        const text = await readFile(to, "utf8")
        assert.doesNotMatch(text, /asta-(tools|flows|assistant|dev):[a-z0-9-]+/)
      } else assert.deepEqual(await readFile(to), await readFile(from), `changed asset: ${from}`)
    }
  }
  for (const skill of catalog.skills) {
    assert.match(skill.id, /^[a-z0-9]+(?:-[a-z0-9]+)*$/)
    assert.ok(skill.id.length <= 64)
    const target = new URL(`../dist/skills/${skill.id}/`, import.meta.url)
    const source = new URL(`../../../plugins/${skill.bundle}/skills/${skill.name}/`, import.meta.url)
    const { frontmatter, content } = splitSkill(await readFile(new URL("SKILL.md", target), "utf8"))
    assert.equal(frontmatter.metadata["opencode/autoinvoke"], false)
    assert.equal(frontmatter["allowed-tools"], undefined)
    assert.doesNotMatch(content, /Bash\(|TaskOutput|run_in_background/)
    for (const dependency of skill.dependencies) {
      assert.ok(catalog.skills.some((entry) => entry.id === dependency))
      assert.ok(content.includes(`{"id":"${dependency}"}`))
    }
    await compareFiles(fileURLToPath(source), fileURLToPath(target))
  }
  const analysis = catalog.skills.find((skill) => skill.id === "asta-tools-analyze-data")
  assert.ok(analysis.dependencies.includes("asta-tools-artifacts"))
})

test("unknown handoff IDs fail the build normalization", () => {
  assert.throws(() => normalizeInstructions("load asta-tools:typo", catalog), /Unknown skill reference/)
})

test("all skills start hidden and remain registered with usable resource paths", async (t) => {
  const dir = await project(t)
  const h = await harness(dir)
  assert.deepEqual(h.advertised(), [])
  assert.equal(h.registry.size, catalog.skills.length + 1)
  assert.equal(h.registry.get("workspace").content, "unrelated")
  assert.equal(existsSync(selectionPath(dir)), false, "startup should not create a selection file")
  assert.deepEqual(h.messages, [])
  for (const entry of catalog.skills) {
    const skill = h.registry.get(entry.id)
    assert.equal(existsSync(skill.path), true)
    assert.ok(skill.content.includes("## OpenCode execution"))
  }
})

test("live toggles hide descriptions without unregistering dependencies or starting a model", async (t) => {
  const dir = await project(t)
  const h = await harness(dir)
  await h.command("enable asta-assistant-run")
  assert.deepEqual(h.advertised(), ["asta-assistant-run"])
  assert.equal(h.registry.get("asta-assistant-do-work").autoinvoke, false)
  assert.match(h.registry.get("asta-assistant-run").content, /asta-assistant-do-work/)
  await h.command("disable asta-assistant-run")
  assert.deepEqual(h.advertised(), [])
  assert.ok(h.registry.get("asta-assistant-run").content)
  assert.deepEqual(h.prompts, [])
  assert.ok(h.messages.every((message) => message.name === "status"))
  assert.ok(h.messages.every((message) => !message.text.includes("asta-tools-find-literature")))
  await h.command("setup")
  assert.equal(h.prompts[0].skills[0].id, "asta-tools-asta-cli")
})

test("bundle selection supports individual exclusions, restart persistence and reset", async (t) => {
  const dir = await project(t)
  const h = await harness(dir)
  await h.command("enable-bundle asta-tools")
  const tools = catalog.skills.filter((skill) => skill.bundle === "asta-tools").map((skill) => skill.id).sort()
  assert.deepEqual(h.advertised(), tools)
  await h.command("disable asta-tools-workspace")
  assert.deepEqual(h.advertised(), tools.filter((id) => id !== "asta-tools-workspace"))
  assert.deepEqual((await harness(dir)).advertised(), h.advertised())
  await h.command("enable asta-tools-workspace")
  assert.deepEqual(h.advertised(), tools)
  await h.command("disable-bundle asta-tools")
  assert.deepEqual(h.advertised(), [])
  await h.command("enable-bundle asta-assistant")
  await h.command("reset")
  assert.deepEqual(h.advertised(), [])
})

test("external changes refresh before prompts; projects and concurrent commands are independent", async (t) => {
  const dir = await project(t)
  const first = await harness(dir)
  const other = await harness(await project(t))
  await writeSelection(selectionPath(dir), parseSelection({ enabledSkills: ["asta-tools-semantic-scholar"] }, catalog))
  assert.deepEqual(first.advertised(), [])
  await first.prompt()
  assert.deepEqual(first.advertised(), ["asta-tools-semantic-scholar"])
  assert.deepEqual(other.advertised(), [])
  await Promise.all([first.command("enable asta-tools-find-literature"), first.command("enable asta-tools-patents")])
  assert.deepEqual(first.advertised(), ["asta-tools-find-literature", "asta-tools-patents", "asta-tools-semantic-scholar"])
  assert.deepEqual([...advertisedIDs(await readSelection(selectionPath(dir), catalog), catalog)].sort(), first.advertised())
})

test("invalid selections and commands do not overwrite project preferences", async (t) => {
  const dir = await project(t)
  const h = await harness(dir)
  await h.command("enable asta-tools-find-literature")
  const before = await readFile(selectionPath(dir), "utf8")
  await assert.rejects(h.command("enable unknown"), /Unknown skill/)
  await assert.rejects(h.command("disable-bundle unknown"), /Unknown bundle/)
  assert.equal(await readFile(selectionPath(dir), "utf8"), before)
  assert.throws(() => parseSelection({ enabledSkills: ["unknown"] }, catalog), /Unknown skill/)
  assert.throws(() => parseSelection({ enabledSkill: [] }, catalog), /Unknown selection field/)
  assert.throws(() => parseSelection({ enabledSkills: null }, catalog), /array of strings/)
  assert.throws(() => changeSelection(parseSelection({}, catalog), catalog, "reset", "extra"), /no arguments/)
})

test("research-challenge copies only explicit OpenCode JSON exports", async (t) => {
  const dir = await project(t)
  await mkdir(join(dir, ".opencode-chat"))
  await mkdir(join(dir, "home"))
  await writeFile(join(dir, ".opencode-chat", "ses_example.json"), '{"messages":[]}\n')
  await writeFile(join(dir, ".opencode-chat", "notes.md"), "not a session export")
  const script = fileURLToPath(new URL("../../../plugins/asta-dev/skills/research-challenge/scripts/copy-transcripts.sh", import.meta.url))
  const destination = join(dir, "conversation")
  const { stdout } = await promisify(execFile)("bash", [script, dir, destination], { env: { ...process.env, HOME: join(dir, "home") } })
  assert.match(stdout, /agent: opencode\nstatus: copied\ncount: 1/)
  assert.deepEqual(await readdir(join(destination, "opencode")), ["ses_example.json"])
  assert.equal(await readFile(join(destination, "opencode", "ses_example.json"), "utf8"), '{"messages":[]}\n')
})
