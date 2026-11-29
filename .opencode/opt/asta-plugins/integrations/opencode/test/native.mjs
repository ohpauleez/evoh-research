import assert from "node:assert/strict"
import { spawn } from "node:child_process"
import { mkdir, readFile, rm, writeFile } from "node:fs/promises"
import { join } from "node:path"
import { pathToFileURL } from "node:url"
import { createServer } from "node:net"
import { setTimeout as delay } from "node:timers/promises"

export async function verifyNativeRuntime(binary, packageRoot, project, t) {
  const sdk = pathToFileURL(join(packageRoot, "..", "@opencode", "plugin", "dist", "promise", "index.js")).href
  const capture = join(project, "capture.json")
  const fixture = join(project, "capture-plugin")
  await mkdir(fixture)
  // Capture the actual assembled prompt and stop before dispatch. A local fake
  // provider gives model resolution a valid target; no real keys/API calls.
  await writeFile(join(fixture, "index.js"), `
import { Plugin, Provider, Model } from ${JSON.stringify(sdk)}
import { writeFile } from "node:fs/promises"
export default Plugin.define({
  id: "asta-test-capture",
  async setup(ctx) {
    let context
    const id = Provider.ID.make("asta-test")
    const model = Model.Info.default(id, Model.ID.make("capture"))
    model.capabilities.tools = true
    await ctx.provider.transform(editor => editor.add({
      info: { ...Provider.Info.empty(id), activation: "enabled", package: "@opencode/ai/providers/openai-compatible", settings: { apiKey: "test-only", baseURL: "http://127.0.0.1:1" } },
      models: [model]
    }))
    await ctx.session.hook("title", event => { event.result = "Asta test" })
    await ctx.session.hook("context", event => {
      context = { system: event.system, messages: event.messages, tools: event.tools }
    })
    await ctx.session.hook("http.request", async event => {
      await writeFile(${JSON.stringify(capture)}, JSON.stringify({ ...context, request: JSON.parse(await event.request.clone().text()) }))
      throw new Error("Asta test: captured before model dispatch")
    })
  }
})
`)
  await writeFile(join(project, "opencode.json"), JSON.stringify({
    plugins: [packageRoot, fixture], model: "asta-test/capture",
  }))
  // Reset the preceding CLI test's selection without injecting a user turn.
  await writeFile(join(project, ".opencode", "asta-skills.json"), "{}\n")
  const home = join(project, "isolated-home")
  await mkdir(home)
  const env = { ...process.env, HOME: home, XDG_CONFIG_HOME: join(home, "config"), XDG_DATA_HOME: join(home, "data"), XDG_STATE_HOME: join(home, "state"), XDG_CACHE_HOME: join(home, "cache") }
  for (const key of Object.keys(env)) {
    if (key.startsWith("OPENCODE_") || /^(ANTHROPIC|OPENAI|GOOGLE|GITHUB|AWS|AZURE|OPENROUTER).*?(KEY|TOKEN|SECRET|PASSWORD)$/.test(key)) delete env[key]
  }
  const reservation = createServer()
  await new Promise((resolve) => reservation.listen(0, "127.0.0.1", resolve))
  const { port } = reservation.address()
  await new Promise((resolve) => reservation.close(resolve))
  let logs = ""
  let authorization
  const server = spawn(binary, ["serve", "--hostname", "127.0.0.1", "--port", String(port)], { cwd: project, env, stdio: ["ignore", "pipe", "pipe"] })
  function record(data) {
    const text = data.toString()
    const password = /server password (\S+)/.exec(text)?.[1]
    if (password) authorization = `Basic ${Buffer.from(`opencode:${password}`).toString("base64")}`
    logs = (logs + text.replace(/server password \S+/g, "server password [redacted]")).slice(-16_000)
  }
  server.stdout.on("data", record)
  server.stderr.on("data", record)
  t.after(async () => {
    if (server.exitCode !== null) return
    server.kill("SIGTERM")
    await Promise.race([new Promise((resolve) => server.once("exit", resolve)), delay(2000)])
    if (server.exitCode === null) server.kill("SIGKILL")
  })
  const base = `http://127.0.0.1:${port}`
  async function request(path, body) {
    const response = await fetch(base + path, {
      method: body === undefined ? "GET" : "POST",
      headers: { "Content-Type": "application/json", ...(authorization ? { authorization } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(30_000),
    })
    assert.ok(response.ok, `${path}: ${response.status} ${await (response.ok ? Promise.resolve("") : response.text())}\n${logs}`)
    return response.status === 204 ? undefined : response.json()
  }
  for (let attempt = 0; ; attempt++) {
    try {
      const response = await fetch(base + "/api/info", { headers: authorization ? { authorization } : {}, signal: AbortSignal.timeout(1000) })
      if (response.ok) break
    } catch { /* server startup */ }
    if (attempt > 200 || server.exitCode !== null) throw new Error(`OpenCode server did not start\n${logs}`)
    await delay(100)
  }
  const location = new URLSearchParams({ "location[directory]": project })
  const { data: session } = await request("/api/session", { title: "Asta native test", location: { directory: project }, model: { providerID: "asta-test", id: "capture" } })
  const skills = async () => (await request(`/api/skill?${location}`)).data.filter((skill) => skill.id.startsWith("asta-"))
  const command = (text) => request(`/api/session/${session.id}/command`, { name: "asta-skills", text })
  const eventsController = new AbortController()
  t.after(() => eventsController.abort())
  const events = await fetch(base + "/api/event", {
    headers: authorization ? { authorization } : {}, signal: eventsController.signal,
  })
  assert.ok(events.ok)
  const reader = events.body.getReader()
  const decoder = new TextDecoder()
  let eventText = ""
  async function statusCommand(text, expected) {
    eventText = ""
    await command(text)
    for (let attempt = 0; attempt < 100; attempt++) {
      const chunk = await Promise.race([
        reader.read(),
        delay(5000, undefined, { ref: false }).then(() => { throw new Error("Asta status event was not delivered while idle") }),
      ])
      assert.ok(!chunk.done)
      eventText += decoder.decode(chunk.value, { stream: true })
      if (eventText.includes('"type":"rpc.asta.status"') && eventText.includes(expected)) return
    }
    throw new Error("Asta status event missing from event stream")
  }
  await statusCommand("list", "0/27 advertised")
  const { version } = JSON.parse(await readFile(join(packageRoot, "package.json"), "utf8"))
  await statusCommand("doctor", `Asta skills version: ${version}`)
  assert.deepEqual((await request(`/api/session/${session.id}/context`)).data, [], "management must not start a model turn or queue transcript input")
  async function snapshot(targetSession = session) {
    await rm(capture, { force: true })
    await request(`/api/session/${targetSession.id}/prompt`, { text: "Capture the prompt without executing research." })
    for (let attempt = 0; attempt < 100; attempt++) {
      try { return JSON.parse(await readFile(capture, "utf8")) } catch { await delay(100) }
    }
    throw new Error(`Prompt capture did not run\n${logs}`)
  }
  const before = await snapshot()
  const initial = await skills()
  assert.equal(initial.length, 27, `${logs}\n${JSON.stringify((await request(`/api/plugin?${location}`)).data.filter((plugin) => plugin.source.type !== "builtin"))}`)
  assert.ok(initial.every((skill) => skill.autoinvoke === false))
  assert.ok(!JSON.stringify(before.request).includes("asta-tools-find-literature"), "disabled descriptor leaked into model request")
  assert.doesNotMatch(JSON.stringify(before.messages), /# Find Literature/)
  await statusCommand("enable asta-tools-find-literature", "1/27 advertised")
  assert.deepEqual((await skills()).filter((skill) => skill.autoinvoke).map((skill) => skill.id), ["asta-tools-find-literature"])
  const enabled = await snapshot()
  function descriptors(snapshot) {
    const request = snapshot.request
    const messages = request.messages ?? request.input ?? []
    const instructions = Array.isArray(messages) ? messages.filter((message) => message.role === "system" || message.role === "developer") : []
    // OpenCode may deliver its dynamic skill catalog as a context block in a
    // user-role message. Inspect that block separately from ordinary history.
    const availableSkills = JSON.stringify(request).match(/<available_skills>[\s\S]*?<\/available_skills>/g)
    const latestUpdate = JSON.stringify(request).match(/<system-update>[\s\S]*?<\/system-update>/g)?.at(-1)
    return JSON.stringify({ instructions, availableSkills, latestUpdate, system: request.system, instructionsText: request.instructions, tools: request.tools })
  }
  assert.ok(descriptors(enabled).includes("asta-tools-find-literature"), "enabled descriptor missing from model request")
  assert.ok(descriptors(enabled).includes('find papers'), "enabled description missing from model request")
  assert.ok(!descriptors(enabled).includes("asta-tools-semantic-scholar"), "unselected dependency advertised")
  assert.doesNotMatch(JSON.stringify(enabled.messages), /# Find Literature/)
  await statusCommand("disable asta-tools-find-literature", "0/27 advertised")
  assert.ok((await skills()).every((skill) => !skill.autoinvoke))
  const disabled = await snapshot()
  assert.ok(!descriptors(disabled).includes("find papers"), "disabled description advertised again instead of a removal update")
  const { data: freshSession } = await request("/api/session", { title: "Asta disabled test", location: { directory: project }, model: { providerID: "asta-test", id: "capture" } })
  const fresh = await snapshot(freshSession)
  assert.ok(!JSON.stringify(fresh.request).includes("asta-tools-find-literature"), "hidden skill advertised in a fresh session")
  await request(`/api/experimental/session/${session.id}/skill`, { id: "asta-tools-find-literature", resume: false })
  const context = await request(`/api/session/${session.id}/context`)
  assert.match(JSON.stringify(context), /# Find Literature/)
  // Turning visibility off cannot remove an explicitly loaded body's history.
  assert.ok((await skills()).every((skill) => !skill.autoinvoke))
}
