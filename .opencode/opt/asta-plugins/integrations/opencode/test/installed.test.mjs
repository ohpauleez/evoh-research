import assert from "node:assert/strict"
import { execFile } from "node:child_process"
import { existsSync } from "node:fs"
import { mkdir, mkdtemp, readFile, rm } from "node:fs/promises"
import { join } from "node:path"
import { tmpdir } from "node:os"
import { promisify } from "node:util"
import test from "node:test"
import { verifyNativeRuntime } from "./native.mjs"
import { Host } from "@opencode/plugin/host"

const execute = promisify(execFile)
const root = new URL("../", import.meta.url)
const temporaryRoot = existsSync("/tmp/opencode") ? "/tmp/opencode" : tmpdir()

test("npm tarball installs with all skills/assets and a working standalone CLI", { timeout: 120_000 }, async (t) => {
  const dir = await mkdtemp(join(temporaryRoot, "asta-package-"))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const { stdout } = await execute("npm", ["pack", "--ignore-scripts", "--json", "--pack-destination", dir], { cwd: root, maxBuffer: 4 * 1024 * 1024 })
  const pack = JSON.parse(stdout)[0]
  const install = join(dir, "installed")
  await mkdir(install)
  await execute("npm", ["install", "--ignore-scripts", "--prefer-offline", "--no-audit", "--no-fund", "--prefix", install, join(dir, pack.filename)], { timeout: 90_000 })
  const packageRoot = join(install, "node_modules", "opencode-asta")
  const parts = Host.resolve({ directory: packageRoot })
  assert.ok(parts.server, "local-directory server entrypoint must resolve")
  assert.ok(parts.tui, "local-directory TUI entrypoint must resolve on OpenCode 2.0.15")
  const { default: plugin } = await import(join(packageRoot, "dist", "index.js"))
  assert.equal(plugin.id, "asta")
  const catalog = JSON.parse(await readFile(join(packageRoot, "dist", "catalog.json"), "utf8"))
  for (const skill of catalog.skills) assert.ok(existsSync(join(packageRoot, "dist", "skills", skill.id, "SKILL.md")))
  assert.ok(existsSync(join(packageRoot, "dist", "skills", "asta-tools-workspace", "assets", "Makefile.managed")))
  assert.ok(existsSync(join(packageRoot, "dist", "skills", "asta-flows-run-workflow", "workflows", "theory-generation.md")))
  assert.ok(existsSync(join(packageRoot, "dist", "LICENSE")))
  const project = join(dir, "project with spaces")
  await mkdir(project)
  const run = (...args) => execute(process.execPath, [join(packageRoot, "dist", "cli.js"), "--project", project, ...args])
  assert.match((await run("list")).stdout, /0\/27 advertised/)
  await run("enable", "asta-tools-find-literature")
  assert.match((await run("list")).stdout, /enabled\tasta-tools-find-literature/)
  await run("disable", "asta-tools-find-literature")
  assert.match((await run("list")).stdout, /manual-only\tasta-tools-find-literature/)
  await assert.rejects(run("enable", "not-a-skill"), /Unknown skill/)
  await t.test("real OpenCode V2 registry, invocation and model prompt visibility", { timeout: 90_000 }, async (t) => {
    let binary = process.env.OPENCODE_BIN ?? "opencode"
    try {
      const { stdout } = await execute(binary, ["--version"])
      if (!/v2\./.test(stdout)) return t.skip("OpenCode V2 is not installed")
    } catch {
      return t.skip("OpenCode V2 is not installed; set OPENCODE_BIN to run the native smoke test")
    }
    await verifyNativeRuntime(binary, packageRoot, project, t)
  })
})
